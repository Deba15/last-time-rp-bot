from simulation.utils import nz
import discord
from discord.ext import commands
from discord import app_commands
from sqlalchemy import Column, Integer, Float, ForeignKey, String, select, desc, func, or_
from sqlalchemy.orm import selectinload

from database.engine import engine, get_session
from database.models import Base, Country, Sector, GameState, RoundLog, Modifier
from utils.formatters import format_currency, create_progress_bar, format_percentage
from utils.permissions import gm_only
from utils.cimkek import ECON_LABELS_HU
from simulation.utils import clamp
from simulation.economy import (
    get_or_create_economic_policy,
    get_optimal_tax_rate,
    get_country_resources,
)
from simulation.crisis import (
    PHASE_LABELS,
    WarReparation,
    get_or_create_global_economy,
    calculate_country_crisis_exposure,
    get_or_create_monetary_state,
    get_inflation_tier,
    calculate_inflation_effects,
    print_money,
    execute_currency_reform,
    impose_war_reparation,
)
from cogs.country import country_autocomplete


SECTOR_LABELS_HU = {
    "agriculture": "🌾 Mezőgazdaság",
    "industry": "🏭 Nehéz- és feldolgozóipar",
    "energy": "⚡ Energiaipar",
    "technology": "🔬 Tudomány és technológia",
    "finance": "🏦 Pénzügy és bankrendszer",
    "military_industry": "⚔️ Hadiipar",
    "services": "🛒 Kereskedelem és szolgáltatások",
    "mining": "⛏️ Bányászat és nyersanyag-kitermelés",
}



def _beruhazasi_tipp(gain: float, lepes: float, egyutthato: float, cimke: str, gdp: float, sym: str) -> str:
    """Ha a beruházás hatása elhanyagolható, megmondja, mennyi kellene egy érezhető lépéshez.
    A hatás: gain = (összeg/GDP)^0.75 × együttható, ebből visszafejtve az összeg."""
    if gain >= lepes * 0.5:
        return ""
    kell = gdp * (lepes / egyutthato) ** (4.0 / 3.0)
    return (f"\n   ↳ Ez a GDP-hez képest kis összeg, a hatása alig érezhető. "
            f"{cimke} kb. **{format_currency(kell, sym)}** kellene egyszerre "
            f"(a GDP {kell / gdp * 100:.1f}%-a).")


# Presztízsprojektek: (min. ár, GDP-arányos ár, stabilitás, korrupció, modifier típusa, értéke, körök, PP)
PRESTIGE_SPECS = {
    "world_expo": (150_000_000.0, 0.06, 0.05, 0.0, "TRADE", 0.10, 3, 25.0),
    "monuments": (100_000_000.0, 0.05, 0.06, -0.025, "TAX_EFFICIENCY", 0.04, 4, 20.0),
    "propaganda": (80_000_000.0, 0.04, 0.04, 0.0, "TAX_EFFICIENCY", 0.06, 3, 15.0),
    "expedition": (120_000_000.0, 0.045, 0.03, 0.0, "TECH_RESEARCH", 0.12, 3, 15.0),
}


class RoundInvestment(Base):
    """Tracks per-round construction/investment spending against Construction Capacity."""
    __tablename__ = "round_investments"

    id = Column(Integer, primary_key=True)
    country_id = Column(Integer, ForeignKey("countries.id"), index=True, nullable=False)
    round_number = Column(Integer, index=True, nullable=False)
    amount = Column(Float, default=0.0, nullable=False)


class KoriBefizetes(Base):
    """Körönként és célterületenként összesített befizetések. A csökkenő hozadékú hatásokat
    (tech, infra, oktatás, szektor-hatékonyság, aranytartalék, segély-PP) az egész körre
    számoljuk, így apró részletekkel sem lehet többet kihozni, mint egyben."""
    __tablename__ = "kori_befizetesek"

    id = Column(Integer, primary_key=True)
    country_id = Column(Integer, ForeignKey("countries.id"), index=True, nullable=False)
    round_number = Column(Integer, index=True, nullable=False)
    celpont = Column(String, index=True, nullable=False)
    amount = Column(Float, default=0.0, nullable=False)


async def _kori_osszeg(session, country_id: int, round_number: int, celpont: str) -> float:
    return float((await session.scalar(
        select(func.coalesce(func.sum(KoriBefizetes.amount), 0.0)).where(
            KoriBefizetes.country_id == country_id,
            KoriBefizetes.round_number == round_number,
            KoriBefizetes.celpont == celpont,
        ))) or 0.0)


def _novekmeny(hatas, elotte: float, utana: float, plafon: float) -> float:
    """Ennyit ad hozzá az új befizetés ahhoz, amit a kör eddigi befizetései már adtak."""
    return max(0.0, min(plafon, hatas(utana)) - min(plafon, hatas(elotte)))


# célterület: (együttható, körönkénti plafon, kijelzett lépés, lépés neve, mértékegység)
BERUHAZAS_HATAS = {
    "infrastructure": (3.5, 0.8, 0.1, "+0,1 szinthez", "szint"),
    "technology": (3.5, 0.8, 0.1, "+0,1 szinthez", "szint"),
    "literacy": (0.35, 0.08, 0.01, "+1 százalékponthoz", "százalékpont"),
}
SZEKTOR_HATEKONYSAG_PLAFON = 0.06
ARANY_PLAFON = 0.15
SEGELY_PP_PLAFON = 30.0  # külföldi segélyből és lobbiból körönként összesen ennyi PP


class EconomyActionsCog(
    commands.GroupCog,
    group_name="economy",
    description="Belső gazdaság: áttekintés, szektorok, adózás, költségvetés, infláció és jóvátételek",
):
    """Cog for macro, monetary, crisis, and domestic economy actions."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def _get_player_country(self, session, user_id: int) -> Country | None:
        stmt = (
            select(Country)
            .options(selectinload(Country.sectors))
            .where(Country.discord_user_id == user_id)
        )
        return await session.scalar(stmt)

    def _calculate_construction_capacity(self, country: Country) -> float:
        """Max investable capital per round based on GDP, infrastructure, and industrial sector weight."""
        gdp = max(500_000.0, float(country.gdp or 1_000_000.0))
        infra = float(country.infrastructure_level or 3.0)
        sectors = getattr(country, "sectors", None) or []
        ind_out = sum(
            float(s.output or 0.0)
            for s in sectors
            if getattr(s, "name", "") in ("industry", "military_industry")
        )
        industry_share = clamp(ind_out / gdp, 0.0, 0.60)
        ratio = 0.15 + (infra * 0.02) + (industry_share * 0.25)
        return gdp * ratio

    async def _get_round_spent(self, session, country_id: int, round_number: int) -> float:
        stmt = select(func.coalesce(func.sum(RoundInvestment.amount), 0.0)).where(
            RoundInvestment.country_id == country_id,
            RoundInvestment.round_number == round_number,
        )
        return float((await session.scalar(stmt)) or 0.0)

    def _calculate_overdrive_cost(self, used_cap: float, amount: float, max_cap: float) -> tuple[float, float]:
        """Split [used_cap, used_cap + amount] across capacity bands (1.0x, 2.2x, 3.5x, 5.0x)."""
        cap = max(1.0, float(max_cap))
        start = max(0.0, float(used_cap))
        end = start + max(0.0, float(amount))
        bands = [
            (0.0, cap, 1.0),
            (cap, 1.5 * cap, 2.2),
            (1.5 * cap, 2.0 * cap, 3.5),
            (2.0 * cap, float("inf"), 5.0),
        ]
        total_cost = 0.0
        for b_start, b_end, mult in bands:
            overlap = max(0.0, min(end, b_end) - max(start, b_start))
            if overlap > 0.0:
                total_cost += overlap * mult
        overtime_amount = max(0.0, end - cap) - max(0.0, start - cap)
        return round(total_cost, 2), round(overtime_amount, 2)

    # -----------------------------------------------------------------
    # 1. /economy overview — Világgazdasági áttekintés
    # -----------------------------------------------------------------
    @app_commands.command(name="overview", description="Világgazdasági áttekintés, konjunktúraciklus és Top 10 GDP rangsor")
    async def overview(self, interaction: discord.Interaction):
        async with get_session() as session:
            top_countries = (
                await session.scalars(select(Country).order_by(desc(Country.gdp)).limit(10))
            ).all()
            all_gdp = (await session.scalars(select(Country.gdp))).all()
            total_gdp = sum(g for g in all_gdp if g)

            global_eco = await get_or_create_global_economy(session)
            phase_label = PHASE_LABELS.get(global_eco.phase, global_eco.phase)

            embed = discord.Embed(title="🌍 Világgazdasági áttekintés", color=discord.Color.gold())
            embed.add_field(name="Összesített világ-GDP", value=format_currency(total_gdp, "$"), inline=True)
            embed.add_field(
                name="Világpiaci ciklus",
                value=f"{phase_label}\nBuborékindex: `{global_eco.bubble_index:.0f}/100`",
                inline=True,
            )

            top_list = "\n".join(
                [
                    f"**{i+1}.** {c.name} (`{c.tag}`): {format_currency(c.gdp or 0, c.currency_symbol)} "
                    f"*({format_percentage(c.gdp_growth_rate or 0)})*"
                    for i, c in enumerate(top_countries)
                ]
            )
            embed.add_field(name="Top 10 gazdaság (GDP)", value=top_list or "Nincs adat.", inline=False)
            await interaction.response.send_message(embed=embed)

    # -----------------------------------------------------------------
    # 2. /economy sectors — Szektorok, nyersanyagok és építési kapacitás
    # -----------------------------------------------------------------
    @app_commands.command(name="sectors", description="Gazdasági szektorok, nyersanyagok és körönkénti építési kapacitás")
    @app_commands.autocomplete(country_tag=country_autocomplete)
    async def sectors(self, interaction: discord.Interaction, country_tag: str | None = None):
        async with get_session() as session:
            if country_tag:
                stmt = (
                    select(Country)
                    .options(selectinload(Country.sectors))
                    .where(Country.tag == country_tag.upper())
                )
            else:
                stmt = (
                    select(Country)
                    .options(selectinload(Country.sectors))
                    .where(Country.discord_user_id == interaction.user.id)
                )

            country = await session.scalar(stmt)
            if not country:
                return await interaction.response.send_message("❌ Ország nem található.", ephemeral=True)

            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1
            max_cap = self._calculate_construction_capacity(country)
            used_cap = await self._get_round_spent(session, country.id, rnd)
            rem_cap = max(0.0, max_cap - used_cap)

            res = await get_country_resources(session, country.id)
            embed = discord.Embed(
                title=f"🏭 Gazdasági szektorok: {country.name} ({country.tag})",
                description=(
                    f"**Nyersanyag-kitermelés:** "
                    f"🔩 Acél: `{res['steel']:.0f}` | 🛢️ Olaj: `{res['oil']:.0f}` | "
                    f"🪙 Alumínium: `{res['aluminium']:.0f}` | ⚙️ Volfrám: `{res['tungsten']:.0f}` | "
                    f"🧱 Króm: `{res['chromium']:.0f}` | 🌳 Kaucsuk: `{res['rubber']:.0f}`\n"
                    f"**🏗️ Építési Kapacitás (Kör #{rnd}):** "
                    f"`{format_currency(rem_cap, country.currency_symbol)}` szabad / "
                    f"`{format_currency(max_cap, country.currency_symbol)}` keret "
                    f"*(túllépésnél: 2.2x / 3.5x / 5.0x túlpörgetési felár)*"
                ),
                color=discord.Color.orange(),
            )

            sectors_list = list(country.sectors)
            if not sectors_list:
                from data.seed_data import ensure_country_sectors
                sectors_list = await ensure_country_sectors(session, country)
                await session.commit()

            if not sectors_list:
                embed.add_field(
                    name="Nincs szektoradat",
                    value="Az ország még nincs inicializálva (`/rp-admin setup`).",
                    inline=False,
                )
            else:
                for sec in sectors_list:
                    label = SECTOR_LABELS_HU.get(sec.name, sec.name.replace("_", " ").title())
                    emp = float(sec.employment or 0.0)
                    eff = float(sec.efficiency or 0.5)
                    grw = float(sec.growth_rate or 0.0)
                    embed.add_field(
                        name=label,
                        value=(
                            f"• Termelés: **{format_currency(sec.output or 0, country.currency_symbol)}**\n"
                            f"• Foglalkoztatás: `{emp * 100:.1f}%` {create_progress_bar(emp, 1.0)}\n"
                            f"• Hatékonyság: `{eff * 100:.0f}%` | Növekedés: `{grw * 100:+.1f}%`"
                        ),
                        inline=True,
                    )

            await interaction.response.send_message(embed=embed)

    # -----------------------------------------------------------------
    # 3. /economy tax — Adókulcs beállítása
    # -----------------------------------------------------------------
    @app_commands.command(name="tax", description="Országos adókulcs beállítása százalékban (pl. 25 = 25%)")
    @app_commands.describe(kulcs_szazalek="Új adókulcs 5% és 75% között (pl. 25)")
    async def set_tax(self, interaction: discord.Interaction, kulcs_szazalek: float):
        if not (5.0 <= kulcs_szazalek <= 75.0):
            return await interaction.response.send_message(
                "❌ Az adókulcsnak **5%** és **75%** között kell lennie!", ephemeral=True
            )

        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            old_rate = (nz(country.tax_rate, 0.25)) * 100.0
            country.tax_rate = kulcs_szazalek / 100.0

            opt = get_optimal_tax_rate(country.economic_system or "hybrid") * 100.0
            diff = kulcs_szazalek - opt

            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1
            session.add(
                RoundLog(
                    round_number=rnd,
                    country_id=country.id,
                    event_type="TAX_CHANGE",
                    description=f"Adókulcs módosítva: {old_rate:.1f}% → {kulcs_szazalek:.1f}%",
                )
            )
            await session.commit()

            if abs(diff) <= 4.0:
                note = "✅ Ez az adókulcs az optimális sávban van a jelenlegi gazdasági rendszeredhez."
            elif diff > 4.0:
                note = f"⚠️ Az optimális ({opt:.0f}%) feletti adó növeli a bevételt, de fékezi a GDP-növekedést."
            else:
                note = f"ℹ️ Az optimális ({opt:.0f}%) alatti adó serkenti a növekedést, de kevesebb adóbevételt hoz."

            await interaction.response.send_message(
                f"📊 **{country.name} ({country.tag})** új adókulcsa: **`{kulcs_szazalek:.1f}%`** *(korábbi: {old_rate:.1f}%)*.\n{note}"
            )

    # -----------------------------------------------------------------
    # 4. /economy budget_set — Állami költségvetési kiadások elosztása
    # -----------------------------------------------------------------
    @app_commands.command(name="budget_set", description="Állami kiadások beállítása a GDP százalékában (pl. 2.5 = GDP 2.5%-a)")
    @app_commands.describe(
        hadugy="Katonai és védelmi kiadások (% GDP, 0.5 - 25.0)",
        jolet="Jóléti és szociális kiadások (% GDP, 0.5 - 20.0)",
        oktatas="Oktatási kiadások (% GDP, 0.5 - 15.0 — növeli az írástudást)",
        egeszsegugy="Egészségügyi kiadások (% GDP, 0.5 - 15.0 — javítja a stabilitást)",
        infrastruktura="Infrastruktúra-fenntartás (% GDP, 0.5 - 15.0 — fejleszti az utakat/vasutat)",
        kutatas="Kutatás-fejlesztési keret (% GDP, 0.5 - 15.0 — növeli a tech-szintet)",
    )
    async def budget_set(
        self,
        interaction: discord.Interaction,
        hadugy: float | None = None,
        jolet: float | None = None,
        oktatas: float | None = None,
        egeszsegugy: float | None = None,
        infrastruktura: float | None = None,
        kutatas: float | None = None,
    ):
        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            policy = await get_or_create_economic_policy(session, country.id)

            if hadugy is not None:
                policy.military_ratio = clamp(hadugy / 100.0, 0.005, 0.25)
            if jolet is not None:
                policy.welfare_ratio = clamp(jolet / 100.0, 0.005, 0.20)
            if oktatas is not None:
                policy.education_ratio = clamp(oktatas / 100.0, 0.005, 0.15)
            if egeszsegugy is not None:
                policy.healthcare_ratio = clamp(egeszsegugy / 100.0, 0.005, 0.15)
            if infrastruktura is not None:
                policy.infrastructure_ratio = clamp(infrastruktura / 100.0, 0.005, 0.15)
            if kutatas is not None:
                policy.research_ratio = clamp(kutatas / 100.0, 0.005, 0.15)

            from simulation.nepszovetseg import KOLCSON_HADUGY, kolcson
            ellenor = policy.military_ratio > KOLCSON_HADUGY and await kolcson(session, country.id) is not None
            if ellenor:
                policy.military_ratio = KOLCSON_HADUGY
            country.military_budget_ratio = policy.military_ratio
            country.civil_budget_ratio = policy.welfare_ratio
            country.research_budget_ratio = policy.research_ratio
            country.infrastructure_budget_ratio = policy.infrastructure_ratio
            country.education_budget_ratio = policy.education_ratio
            country.healthcare_budget_ratio = policy.healthcare_ratio

            await session.commit()

            from simulation.economy import kotelezo_minimumok
            gdp = country.gdp or 0.0
            sym = country.currency_symbol
            m = kotelezo_minimumok(country)
            # (név, beállított arány, kötelező minimum): ténylegesen a kettő közül a nagyobb megy ki
            tetelek = [
                ("🪖 Hadügy", policy.military_ratio, 0.0),
                ("🏛️ Jólét", policy.welfare_ratio, m["welfare"]),
                ("🎓 Oktatás", policy.education_ratio, m["edu"]),
                ("🩺 Egészségügy", policy.healthcare_ratio, m["healthcare"]),
                ("🛤️ Infrastruktúra", policy.infrastructure_ratio, m["infra"]),
                ("🔬 Kutatás-fejlesztés", policy.research_ratio, m["tech"]),
            ]
            total_pct = m["admin"] + sum(max(r, minimum) for _, r, minimum in tetelek)

            embed = discord.Embed(
                title=f"📑 Állami költségvetési terv — {country.name} ({country.tag})",
                description=(
                    f"Összesített tervezett kiadás: **GDP `{total_pct * 100:.1f}%`-a** "
                    f"(~{format_currency(gdp * total_pct, sym)} / kör)\n"
                    f"Ebből a kötelező közigazgatás: `{m['admin'] * 100:.1f}%` "
                    f"({format_currency(gdp * m['admin'], sym)}), ez minden országnak jár, nem állítható."
                ),
                color=discord.Color.blue(),
            )
            alatta = []
            for nev, r, minimum in tetelek:
                ertek = f"`{r * 100:.1f}%` ({format_currency(gdp * r, sym)})"
                if r < minimum:
                    ertek += f"\n↳ a kötelező minimum `{minimum * 100:.1f}%`, ennyi megy ki"
                    alatta.append(nev.split(" ", 1)[1])
                embed.add_field(name=nev, value=ertek, inline=True)
            if alatta:
                embed.set_footer(text="A minimum alatti tételeknél (" + ", ".join(alatta) + ") az állam akkor is a "
                                      "minimumot fizeti, ha kevesebbet állítasz be.")
            if ellenor:
                embed.add_field(name="🕊️ Népszövetségi ellenőr", value=f"A kölcsön törlesztéséig a hadügy legfeljebb "
                                f"`{KOLCSON_HADUGY * 100:.0f}%` lehet, ezért ennyire állt be.", inline=False)

            await interaction.response.send_message(embed=embed)

    # -----------------------------------------------------------------
    # 5. /economy invest — Beruházás Építési Kapacitás limittel
    # -----------------------------------------------------------------
    @app_commands.command(name="invest", description="Állami beruházás a kincstárból (körönkénti építési kapacitás erejéig)")
    @app_commands.choices(
        celpont=[
            app_commands.Choice(name="🛤️ Országos infrastruktúra (utak, vasút, kikötők)", value="infrastructure"),
            app_commands.Choice(name="🔬 Tudományos és technológiai fejlesztés", value="technology"),
            app_commands.Choice(name="🎓 Közoktatás és szakképzés", value="literacy"),
            app_commands.Choice(name="🏭 Nehéz- és feldolgozóipar (szektor)", value="sector:industry"),
            app_commands.Choice(name="⚔️ Hadiipar és fegyvergyártás (szektor)", value="sector:military_industry"),
            app_commands.Choice(name="🌾 Mezőgazdaság és élelmiszeripar (szektor)", value="sector:agriculture"),
            app_commands.Choice(name="⚡ Energiaipar és villamosítás (szektor)", value="sector:energy"),
            app_commands.Choice(name="⛏️ Bányászat és nyersanyag-kitermelés (szektor)", value="sector:mining"),
        ]
    )
    @app_commands.describe(osszeg="A kincstárból beruházandó összeg")
    async def invest(self, interaction: discord.Interaction, celpont: app_commands.Choice[str], osszeg: float):
        if osszeg <= 0:
            return await interaction.response.send_message("❌ A beruházási összegnek 0-nál nagyobbnak kell lennie.", ephemeral=True)

        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1

            max_cap = self._calculate_construction_capacity(country)
            used_cap = await self._get_round_spent(session, country.id, rnd)
            rem_cap = max(0.0, max_cap - used_cap)

            total_cost, overtime_amt = self._calculate_overdrive_cost(used_cap, osszeg, max_cap)
            surcharge = max(0.0, total_cost - osszeg)

            val = celpont.value
            sym = country.currency_symbol
            gdp_ref = max(100_000.0, float(country.gdp or 1_000_000.0))
            ratio = osszeg / gdp_ref
            # a kör eddigi befizetései ugyanide: a hatás a kör összegére számít, nem befizetésenként
            elozo = await _kori_osszeg(session, country.id, rnd, val)
            gain = 0.0
            plafonon = False
            if val in BERUHAZAS_HATAS:
                egyutt, plafon, _, _, egyseg = BERUHAZAS_HATAS[val]
                hatas = lambda x: ((x / gdp_ref) ** 0.75) * egyutt
                gain = _novekmeny(hatas, elozo, elozo + osszeg, plafon)
                plafonon = hatas(elozo + osszeg) >= plafon
                if gain <= 0.0:
                    lepes = f"{plafon:.2f}".replace(".", ",") if egyseg == "szint" else f"{plafon * 100:.0f}"
                    return await interaction.response.send_message(
                        f"ℹ️ Ide ebben a körben már a legnagyobb hatást hozó összeget beruháztad "
                        f"(+{lepes} {egyseg} körönként). Ami most menne, hatás nélkül veszne el, "
                        f"ezért nem vontam le semmit. A következő körben folytathatod.",
                        ephemeral=True,
                    )

            treasury = float(country.treasury or 0.0)
            if treasury < total_cost:
                return await interaction.response.send_message(
                    f"❌ Nincs elég fedezet a kincstárban!\n"
                    f"• Szükséges végösszeg: **{format_currency(total_cost, country.currency_symbol)}** "
                    f"*(ebből túlpörgetési felár: `{format_currency(surcharge, country.currency_symbol)}`)*\n"
                    f"• Normál (1.0x) áron még felhasználható keret: `{format_currency(rem_cap, country.currency_symbol)}`\n"
                    f"• Elérhető kincstár: **{format_currency(treasury, country.currency_symbol)}**",
                    ephemeral=True,
                )

            country.treasury = treasury - total_cost
            country.construction_used_this_round = round(used_cap + osszeg, 2)
            session.add(RoundInvestment(country_id=country.id, round_number=rnd, amount=osszeg))
            session.add(KoriBefizetes(country_id=country.id, round_number=rnd, celpont=val, amount=osszeg))

            overdrive_note = ""
            if overtime_amt > 0.0:
                overtime_ratio = overtime_amt / max(1.0, max_cap)
                mon = await get_or_create_monetary_state(session, country.id)
                mon.inflation_rate = round((mon.inflation_rate or 0.025) + min(0.06, overtime_ratio * 0.025), 4)
                g_eco = await get_or_create_global_economy(session)
                g_eco.bubble_index = round(clamp((g_eco.bubble_index or 22.0) + min(2.0, overtime_ratio * 0.8), 0.0, 100.0), 1)
                overdrive_note = (
                    f"\n• **Túlpörgetési felár:** `{format_currency(surcharge, country.currency_symbol)}` "
                    f"| **Kincstárból levont végösszeg:** `{format_currency(total_cost, country.currency_symbol)}`"
                )

            tipp = ""
            if val in BERUHAZAS_HATAS:
                _, plafon, lepes, cimke, egyseg = BERUHAZAS_HATAS[val]
                if plafonon:
                    hatar = f"{plafon:.1f}".replace(".", ",") if egyseg == "szint" else f"{plafon * 100:.0f}"
                    tipp = (f"\n   ↳ Ezzel elérted a körönkénti +{hatar} {egyseg} határt. "
                            f"Ide a következő körben fektethetsz újra.")
                elif elozo <= 0.0:
                    tipp = _beruhazasi_tipp(gain, lepes, BERUHAZAS_HATAS[val][0], cimke, gdp_ref, sym)
            if val == "infrastructure":
                old_v = country.infrastructure_level or 3.0
                country.infrastructure_level = clamp(old_v + gain, 0.5, 10.0)
                result_txt = (f"Infrastruktúra szint: `{old_v:.2f}` → **`{country.infrastructure_level:.2f}/10`** "
                              f"(`{country.infrastructure_level - old_v:+.3f}`)")
                result_txt += tipp
            elif val == "technology":
                old_v = country.technology_level or 3.0
                country.technology_level = clamp(old_v + gain, 0.5, 10.0)
                result_txt = (f"Technológiai szint: `{old_v:.2f}` → **`{country.technology_level:.2f}/10`** "
                              f"(`{country.technology_level - old_v:+.3f}`)")
                result_txt += tipp
            elif val == "literacy":
                old_v = nz(country.literacy_rate, 0.5)
                country.literacy_rate = clamp(old_v + gain, 0.05, 1.0)
                valt = (country.literacy_rate - old_v) * 100
                result_txt = (f"Írástudási ráta: `{old_v * 100:.1f}%` → **`{country.literacy_rate * 100:.1f}%`** "
                              f"(`{valt:+.3f}` százalékpont)")
                result_txt += tipp
            else:
                sec_name = val.split(":", 1)[1]
                sector = next((s for s in country.sectors if s.name == sec_name), None)
                if not sector:
                    sector = Sector(
                        country_id=country.id,
                        name=sec_name,
                        output=gdp_ref * 0.05,
                        employment=0.10,
                        growth_rate=0.02,
                        efficiency=0.50,
                    )
                    session.add(sector)
                old_out = float(sector.output or 0.0)
                sector.output = old_out + (osszeg * 0.85)
                eff_gain = _novekmeny(lambda x: x / gdp_ref * 0.6, elozo, elozo + osszeg, SZEKTOR_HATEKONYSAG_PLAFON)
                sector.efficiency = clamp((sector.efficiency or 0.5) + eff_gain, 0.1, 1.5)
                result_txt = (
                    f"{SECTOR_LABELS_HU.get(sec_name, sec_name)} termelése: "
                    f"`{format_currency(old_out, country.currency_symbol)}` → **`{format_currency(sector.output, country.currency_symbol)}`** "
                    f"(Hatékonyság: `{sector.efficiency * 100:.0f}%`)"
                )

            session.add(
                RoundLog(
                    round_number=rnd,
                    country_id=country.id,
                    event_type="INVESTMENT",
                    description=f"Állami beruházás ({celpont.name.split(' (')[0]}): {format_currency(osszeg, country.currency_symbol)}",
                )
            )
            await session.commit()

            new_rem = max(0.0, rem_cap - osszeg)
            embed = discord.Embed(
                title=f"🏗️ Állami beruházás teljesítve — {country.name} ({country.tag})",
                description=(
                    f"• **Célterület:** {celpont.name.split(' (')[0]}\n"
                    f"• **Befektetett (effektív):** `{format_currency(osszeg, country.currency_symbol)}`{overdrive_note}\n"
                    f"• **Eredmény:** {result_txt}\n"
                    f"• **Maradék kincstár:** `{format_currency(country.treasury, country.currency_symbol)}`\n"
                    f"• **Ebben a körben még beruházható ({rnd}. kör):** `{format_currency(new_rem, country.currency_symbol)}`"
                ),
                color=discord.Color.green(),
            )
            await interaction.response.send_message(embed=embed)

    # -----------------------------------------------------------------
    # 6. /economy debt — Államadósság törlesztése vagy hitelfelvétel
    # -----------------------------------------------------------------
    @app_commands.command(name="debt", description="Államadósság törlesztése vagy államkötvény-kibocsátás (hitelfelvétel)")
    @app_commands.choices(
        muvelet=[
            app_commands.Choice(name="💳 Adósságtörlesztés (csökkenti a kamatterhet)", value="repay"),
            app_commands.Choice(name="🏦 Államkötvény-kibocsátás / hitelfelvétel (max. GDP 100%-áig)", value="borrow"),
        ]
    )
    async def manage_debt(self, interaction: discord.Interaction, muvelet: app_commands.Choice[str], osszeg: float):
        if osszeg <= 0:
            return await interaction.response.send_message("❌ Az összegnek 0-nál nagyobbnak kell lennie.", ephemeral=True)

        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            debt = float(country.national_debt or 0.0)
            treasury = float(country.treasury or 0.0)
            gdp = max(100_000.0, float(country.gdp or 1_000_000.0))

            if muvelet.value == "repay":
                if debt <= 0:
                    return await interaction.response.send_message("ℹ️ Az országodnak jelenleg nincs államadóssága!", ephemeral=True)
                actual = min(osszeg, debt)
                if treasury < actual:
                    return await interaction.response.send_message(
                        f"❌ Nincs elég pénz a kincstárban! Elérhető: **{format_currency(treasury, country.currency_symbol)}**",
                        ephemeral=True,
                    )
                country.treasury = treasury - actual
                country.national_debt = max(0.0, debt - actual)
                country.stability = clamp((nz(country.stability, 0.5)) + 0.005, 0.0, 0.95)
                msg = (
                    f"💳 **{country.name} ({country.tag})** törlesztett **`{format_currency(actual, country.currency_symbol)}`** államadósságot!\n"
                    f"• **Új államadósság:** `{format_currency(country.national_debt, country.currency_symbol)}` | "
                    f"**Kincstár:** `{format_currency(country.treasury, country.currency_symbol)}`"
                )
            else:
                max_debt = gdp * 1.0
                if debt + osszeg > max_debt:
                    avail = max(0.0, max_debt - debt)
                    return await interaction.response.send_message(
                        f"❌ A hitelezők nem jegyeznek ennyi államkötvényt! Maximálisan felvehető hitelkeret: **{format_currency(avail, country.currency_symbol)}**",
                        ephemeral=True,
                    )
                country.national_debt = debt + osszeg
                country.treasury = treasury + osszeg
                stab_hit = min(0.03, (osszeg / gdp) * 0.08)
                country.stability = clamp((nz(country.stability, 0.5)) - stab_hit, 0.0, 0.95)
                msg = (
                    f"🏦 **{country.name} ({country.tag})** **`{format_currency(osszeg, country.currency_symbol)}`** értékben államkötvényt bocsátott ki!\n"
                    f"• **Új államadósság:** `{format_currency(country.national_debt, country.currency_symbol)}` *(Kamat: 3%/kör)*\n"
                    f"• **Új kincstár:** `{format_currency(country.treasury, country.currency_symbol)}` | Stabilitás változás: `-{stab_hit * 100:.1f}%`"
                )

            await session.commit()
            await interaction.response.send_message(msg)

    # -----------------------------------------------------------------
    # 7. /economy system — Gazdasági rendszer átalakítása
    # -----------------------------------------------------------------
    @app_commands.command(name="system", description="Gazdasági rendszer átállítása (költség: max. GDP 3% / kincstár 35% + 4% stabilitásvesztés)")
    @app_commands.choices(
        uj_rendszer=[
            app_commands.Choice(name="🏛️ Szabadpiaci kapitalizmus (gyors növekedés, ideális adó: 22%)", value="free_market"),
            app_commands.Choice(name="⚖️ Vegyes / irányított gazdaság (kiegyensúlyozott, ideális adó: 35%)", value="hybrid"),
            app_commands.Choice(name="🏭 Állami tervgazdaság (magas adóbevétel, ideális adó: 55%)", value="planned"),
        ]
    )
    async def change_system(self, interaction: discord.Interaction, uj_rendszer: app_commands.Choice[str]):
        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            if country.economic_system == uj_rendszer.value:
                return await interaction.response.send_message("ℹ️ Már ez a gazdasági rendszer van érvényben az országodban.", ephemeral=True)

            gdp_val = float(country.gdp or 0.0)
            treasury_val = float(country.treasury or 0.0)
            cost = round(min(gdp_val * 0.03, max(50_000_000.0, treasury_val * 0.35)), 2)

            if treasury_val < cost:
                return await interaction.response.send_message(
                    f"❌ A gazdasági szerkezetváltáshoz **`{format_currency(cost, country.currency_symbol)}`** szükséges a kincstárban!",
                    ephemeral=True,
                )

            country.treasury = treasury_val - cost
            country.economic_system = uj_rendszer.value
            country.stability = clamp((nz(country.stability, 0.5)) - 0.04, 0.0, 0.95)

            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1
            session.add(
                RoundLog(
                    round_number=rnd,
                    country_id=country.id,
                    event_type="ECONOMIC_REFORM",
                    description=f"Gazdasági rendszer átállítva: {uj_rendszer.name.split(' (')[0]}",
                )
            )
            await session.commit()

            await interaction.response.send_message(
                f"⚙️ **{country.name} ({country.tag})** gazdasági rendszert váltott: mostantól **{uj_rendszer.name.split(' (')[0]}**.\n"
                f"• Átállási költség: `{format_currency(cost, country.currency_symbol)}` | Átmeneti stabilitáscsökkenés: `-4.0%`"
            )

    # -----------------------------------------------------------------
    # 8. /economy crisis — Világválság és Inflációs jelentés
    # -----------------------------------------------------------------
    @app_commands.command(name="crisis", description="Világgazdasági ciklus, buborékindex, infláció és válságkitettség megtekintése")
    async def crisis_status(self, interaction: discord.Interaction):
        async with get_session() as session:
            global_eco = await get_or_create_global_economy(session)
            country = await self._get_player_country(session, interaction.user.id)

            phase_label = PHASE_LABELS.get(global_eco.phase, global_eco.phase)
            embed = discord.Embed(
                title="📉 Világgazdasági ciklus & monetáris stabilitás",
                description=(
                    f"• **Jelenlegi világpiaci fázis:** {phase_label}\n"
                    f"• **Spekulációs buborékindex:** `{global_eco.bubble_index:.1f} / 100.0` "
                    f"{create_progress_bar(global_eco.bubble_index, 100.0)}\n"
                    f"• **Válság súlyossága:** `{global_eco.crisis_severity:.2f}x` | "
                    f"**Vámháborús feszültség:** `{global_eco.protectionism_heat:.1f}`"
                ),
                color=discord.Color.dark_red() if global_eco.phase == "depression" else discord.Color.gold(),
            )

            if country:
                exp = calculate_country_crisis_exposure(country, global_eco)
                mon = await get_or_create_monetary_state(session, country.id)
                _, tier_label = get_inflation_tier(mon.inflation_rate)
                infl_fx = calculate_inflation_effects(mon.inflation_rate)

                embed.add_field(
                    name=f"🏛️ Saját gazdasági kitettség — {country.name} ({country.tag})",
                    value=(
                        f"• **Rendszerszintű kitettség:** `{exp['exposure_mult']:.2f}x` ({ECON_LABELS_HU.get(country.economic_system, country.economic_system)})\n"
                        f"• **Világpiaci GDP-hatás:** `{exp['growth_delta'] * 100:+.2f}%` / kör | "
                        f"**Kereskedelmi szorzó:** `{exp['trade_mult']:.2f}x`\n"
                        f"• **Valutaállapot:** {tier_label}\n"
                        f"• **Inflációs ráta:** **`{mon.inflation_rate * 100:.1f}%`** | "
                        f"**Aranyfedezet:** `{mon.gold_reserve_ratio * 100:.0f}%`\n"
                        f"• **Adóbeszedési reálérték:** `{infl_fx['tax_collection_mult'] * 100:.0f}%` | "
                        f"**Automatikus hiánypénznyomtatás:** `{'BE' if mon.auto_monetize_deficit else 'KI'}`"
                    ),
                    inline=False,
                )

            await interaction.response.send_message(embed=embed)

    # -----------------------------------------------------------------
    # 9. /economy monetary — Pénznyomtatás, megszorítás és Valutareform
    # -----------------------------------------------------------------
    @app_commands.command(name="monetary", description="Jegybanki politika: pénznyomtatás, megszorítás vagy valutareform (Rentenmark)")
    @app_commands.choices(
        muvelet=[
            app_commands.Choice(name="🖨️ Fedezetlen pénznyomtatás (azonnali tőke, inflációt okoz)", value="print"),
            app_commands.Choice(name="📉 Jegybanki kamatemelés & megszorítás (-4.5% infláció, -1.5% stabilitás)", value="tighten"),
            app_commands.Choice(name="💱 Valutareform / Rentenmark (8%+ infláció megállítása, költség: GDP 8%-a)", value="reform"),
            app_commands.Choice(name="🔄 Automatikus hiánypénznyomtatás KI/BE kapcsolása", value="toggle_auto"),
        ]
    )
    @app_commands.describe(osszeg="Pénznyomtatásnál a nyomtatandó összeg (alapértelmezett: GDP 5%-a)")
    async def monetary_policy(
        self,
        interaction: discord.Interaction,
        muvelet: app_commands.Choice[str],
        osszeg: float | None = None,
    ):
        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1
            mon = await get_or_create_monetary_state(session, country.id)
            gdp = max(100_000.0, float(country.gdp or 1_000_000.0))

            if muvelet.value == "print":
                amount = float(osszeg) if (osszeg and osszeg > 0) else round(gdp * 0.05, 2)
                if amount > gdp * 0.50:
                    return await interaction.response.send_message(
                        "❌ Egyszerre legfeljebb a GDP 50%-ának megfelelő bankjegyet bocsáthatsz ki!",
                        ephemeral=True,
                    )
                res = await print_money(session, country, amount, rnd, reason="Kormányzati pénznyomtatás")
                _, tier_label = get_inflation_tier(res["new_inflation"])
                await session.commit()
                return await interaction.response.send_message(
                    f"🖨️ Pénznyomtatás: **{country.name} ({country.tag})** **`{format_currency(amount, country.currency_symbol)}`** "
                    f"fedezetlen bankjegyet bocsátott ki!\n"
                    f"• **Infláció:** `{res['old_inflation'] * 100:.1f}%` → **`{res['new_inflation'] * 100:.1f}%`** ({tier_label})\n"
                    f"• **Aranyfedezet:** `{res['gold_reserve'] * 100:.0f}%` | **Új kincstár:** `{format_currency(country.treasury, country.currency_symbol)}`"
                )

            if muvelet.value == "tighten":
                if mon.inflation_rate <= 0.02:
                    return await interaction.response.send_message("ℹ️ Az infláció már alacsony, nincs szükség kamatemelésre.", ephemeral=True)
                old_inf = mon.inflation_rate
                mon.inflation_rate = round(max(0.015, old_inf - 0.045), 4)
                mon.gold_reserve_ratio = round(clamp(mon.gold_reserve_ratio + 0.02, 0.02, 0.90), 3)
                country.stability = clamp((nz(country.stability, 0.5)) - 0.015, 0.0, 0.95)
                await session.commit()
                return await interaction.response.send_message(
                    f"📉 **Jegybanki kamatemelés!** **{country.name} ({country.tag})** szigorította a pénzpolitikát.\n"
                    f"• **Infláció:** `{old_inf * 100:.1f}%` → **`{mon.inflation_rate * 100:.1f}%`** | Stabilitás: `-1.5%`"
                )

            if muvelet.value == "reform":
                res = await execute_currency_reform(session, country, rnd)
                if not res["ok"]:
                    return await interaction.response.send_message(f"❌ {res['error']}", ephemeral=True)
                await session.commit()
                loan_note = " *(nemzetközi stabilizációs hitelből finanszírozva)*" if res["used_loan"] else ""
                return await interaction.response.send_message(
                    f"💱 **VALUTAREFORM (RENTENMARK)!** **{country.name} ({country.tag})** új, stabil valutát vezetett be!\n"
                    f"• **Infláció megfékezve:** `{res['old_inflation'] * 100:.1f}%` → **`3.5%`**\n"
                    f"• **Stabilizációs költség:** `{format_currency(res['cost'], country.currency_symbol)}`{loan_note} | Stabilitás: `+2.0%`"
                )

            mon.auto_monetize_deficit = not mon.auto_monetize_deficit
            await session.commit()
            state_txt = "BEKAPCSOLVA (hiány esetén a jegybank pénzt nyomtat)" if mon.auto_monetize_deficit else "KIKAPCSOLVA (hiány esetén államadósság / csőd)"
            await interaction.response.send_message(
                f"🔄 **{country.name} ({country.tag})** automatikus hiány-monetizációja: **{state_txt}**."
            )

    # -----------------------------------------------------------------
    # 10. /economy reparations — Háborús jóvátételek megtekintése / előtörlesztése
    # -----------------------------------------------------------------
    @app_commands.command(name="reparations", description="Aktív háborús jóvátételek megtekintése vagy rendkívüli előtörlesztése")
    @app_commands.describe(elotorlesztes="Opcionális: azonnal befizetendő összeg a legkorábbi jóvátételbe")
    async def reparations(self, interaction: discord.Interaction, elotorlesztes: float | None = None):
        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            reps = (
                await session.scalars(
                    select(WarReparation).where(
                        WarReparation.is_active == True,
                        or_(
                            WarReparation.payer_id == country.id,
                            WarReparation.receiver_id == country.id,
                        ),
                    )
                )
            ).all()

            if elotorlesztes is not None and elotorlesztes > 0:
                outgoing = [r for r in reps if r.payer_id == country.id]
                if not outgoing:
                    return await interaction.response.send_message("ℹ️ Nincs fizetendő háborús jóvátételed.", ephemeral=True)
                target_rep = outgoing[0]
                pay_amt = min(float(elotorlesztes), float(target_rep.remaining_amount))
                if (country.treasury or 0.0) < pay_amt:
                    return await interaction.response.send_message(
                        f"❌ Nincs elég pénz a kincstárban! Elérhető: `{format_currency(country.treasury or 0.0, country.currency_symbol)}`",
                        ephemeral=True,
                    )
                rec = await session.get(Country, target_rep.receiver_id)
                country.treasury -= pay_amt
                if rec:
                    rec.treasury = float(rec.treasury or 0.0) + pay_amt
                target_rep.remaining_amount = round(max(0.0, target_rep.remaining_amount - pay_amt), 2)
                if target_rep.remaining_amount <= 0.01:
                    target_rep.is_active = False
                await session.commit()
                return await interaction.response.send_message(
                    f"💸 **{country.name} ({country.tag})** előtörlesztett **`{format_currency(pay_amt, country.currency_symbol)}`** "
                    f"háborús jóvátételt **{rec.name if rec else 'győztes fél'}** részére! "
                    f"Hátralék: `{format_currency(target_rep.remaining_amount, country.currency_symbol)}`."
                )

            if not reps:
                return await interaction.response.send_message(
                    f"🕊️ **{country.name} ({country.tag})** jelenleg sem nem fizet, sem nem kap háborús jóvátételt.",
                    ephemeral=True,
                )

            embed = discord.Embed(
                title=f"📜 Háborús jóvátételek — {country.name} ({country.tag})",
                color=discord.Color.dark_gold(),
            )
            for r in reps[:10]:
                payer = await session.get(Country, r.payer_id)
                rec = await session.get(Country, r.receiver_id)
                direction = "📤 Fizetendő" if r.payer_id == country.id else "📥 Befolyó"
                embed.add_field(
                    name=f"{direction} — {r.war_name} (#{r.id})",
                    value=(
                        f"• **Felek:** `{payer.tag if payer else '?'}` → `{rec.tag if rec else '?'}`\n"
                        f"• **Részlet / kör:** `{format_currency(r.per_round_amount, '$')}` "
                        f"*(Hátralévő körök: `{r.remaining_rounds}`)*\n"
                        f"• **Hátralévő összeg:** `{format_currency(r.remaining_amount, '$')}` / `{format_currency(r.total_amount, '$')}`"
                    ),
                    inline=False,
                )
            await interaction.response.send_message(embed=embed)

    # -----------------------------------------------------------------
    # 11. /economy impose_reparations — [GM] Jóvátétel kivetése
    # -----------------------------------------------------------------
    @app_commands.command(name="impose_reparations", description="[GM] Háborús jóvátétel kivetése vesztes országra")
    @app_commands.autocomplete(payer_tag=country_autocomplete, receiver_tag=country_autocomplete)
    @gm_only()
    async def gm_impose_reparations(
        self,
        interaction: discord.Interaction,
        payer_tag: str,
        receiver_tag: str,
        total_amount: float,
        rounds: int = 8,
        war_name: str = "Békeszerződéses jóvátétel",
    ):
        if total_amount <= 0 or rounds <= 0:
            return await interaction.response.send_message("❌ Az összegnek és a körszámnak pozitívnak kell lennie.", ephemeral=True)

        async with get_session() as session:
            payer = await session.scalar(select(Country).where(Country.tag == payer_tag.upper()))
            receiver = await session.scalar(select(Country).where(Country.tag == receiver_tag.upper()))
            if not payer or not receiver or payer.id == receiver.id:
                return await interaction.response.send_message("❌ Érvénytelen fizető vagy kedvezményezett ország.", ephemeral=True)

            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1
            rep = await impose_war_reparation(
                session, payer.id, receiver.id, total_amount, rounds, war_name, rnd
            )
            await session.commit()

            await interaction.response.send_message(
                f"📜 **[GM] Háborús jóvátétel elrendelve ({war_name})!**\n"
                f"• **Fizető:** {payer.name} ({payer.tag}) → **Kedvezményezett:** {receiver.name} ({receiver.tag})\n"
                f"• **Teljes összeg:** `{format_currency(rep.total_amount, '$')}` (`{rep.remaining_rounds}` körön át, "
                f"`{format_currency(rep.per_round_amount, '$')}/kör`)"
            )

    # -----------------------------------------------------------------
    # 12. /economy prestige — Nem-GDP megaprojektek
    # -----------------------------------------------------------------
    @app_commands.command(name="prestige", description="Nem-GDP presztízs megaprojekt indítása (stabilitás, modifier és PP)")
    @app_commands.choices(
        projekt=[
            app_commands.Choice(name="🌍 Világkiállítás / Olimpia (GDP 6%, min. 150M)", value="world_expo"),
            app_commands.Choice(name="🏛️ Monumentális Középületek (GDP 5%, min. 100M)", value="monuments"),
            app_commands.Choice(name="📻 Állami Rádió- és Filmpropaganda (GDP 4%, min. 80M)", value="propaganda"),
            app_commands.Choice(name="🧭 Nemzeti Expedíció / Rekordprogram (GDP 4.5%, min. 120M)", value="expedition"),
        ]
    )
    async def prestige_project(self, interaction: discord.Interaction, projekt: app_commands.Choice[str]):
        code = projekt.value
        specs = PRESTIGE_SPECS
        floor_cost, gdp_pct, stab_gain, corr_delta, mod_type, mod_val, dur, pp_gain = specs[code]
        marker = f"[PRESTIGE_{code.upper()}]"

        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            active_mod = await session.scalar(
                select(Modifier).where(
                    Modifier.country_id == country.id,
                    Modifier.is_active == True,
                    Modifier.name.contains(marker),
                )
            )
            if active_mod:
                return await interaction.response.send_message(
                    f"⏳ Ez a presztízsprojekt már aktív (lejár: Kör #{active_mod.expires_round})!",
                    ephemeral=True,
                )

            gdp = float(country.gdp or 0.0)
            cost = round(max(floor_cost, gdp * gdp_pct), 2)
            treasury = float(country.treasury or 0.0)
            if treasury < cost:
                return await interaction.response.send_message(
                    f"❌ Nincs elég fedezet! Szükséges: **{format_currency(cost, country.currency_symbol)}**, "
                    f"elérhető: **{format_currency(treasury, country.currency_symbol)}**.",
                    ephemeral=True,
                )

            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1

            country.treasury = treasury - cost
            country.stability = clamp((nz(country.stability, 0.5)) + stab_gain, 0.0, 0.95)
            if corr_delta != 0.0:
                country.corruption = clamp((nz(country.corruption, 0.3)) + corr_delta, 0.0, 1.0)

            session.add(
                Modifier(
                    country_id=country.id,
                    name=f"{projekt.name} {marker}",
                    modifier_type=mod_type,
                    value=mod_val,
                    description=f"Presztízsprojekt ({code})",
                    applied_round=rnd,
                    expires_round=rnd + dur,
                    is_active=True,
                )
            )

            pp_note = ""
            try:
                from cogs.internal_affairs import get_or_create_political_profile
                pol = await get_or_create_political_profile(session, country.id)
                if hasattr(pol, "political_power"):
                    pol.political_power = clamp((pol.political_power or 50.0) + pp_gain, 0.0, 200.0)
                    pp_note = f" | `+{pp_gain:.0f} PP`"
            except Exception:
                pass

            session.add(
                RoundLog(
                    round_number=rnd,
                    country_id=country.id,
                    event_type="PRESTIGE_PROJECT",
                    description=f"Presztízsprojekt: {projekt.name} ({format_currency(cost, country.currency_symbol)})",
                )
            )
            await session.commit()

            corr_txt = f" | Korrupció: `{corr_delta * 100:+.1f}%`" if corr_delta != 0.0 else ""
            await interaction.response.send_message(
                f"🏆 **PRESZTÍZSPROJEKT:** **{country.name} ({country.tag})** elindította: **{projekt.name}**!\n"
                f"• **Költség:** `{format_currency(cost, country.currency_symbol)}` *(ÉK-t nem fogyaszt)*\n"
                f"• **Azonnali hatás:** Stabilitás `+{stab_gain * 100:.1f}%`{corr_txt}{pp_note} | "
                f"**Modifier:** `{mod_type} {mod_val:+.2f}` ({dur} kör)"
            )

    # -----------------------------------------------------------------
    # 13. /economy gold_reserve — Nemesfém- és devizatartalék vásárlás
    # -----------------------------------------------------------------
    @app_commands.command(name="gold_reserve", description="Arany- és devizatartalék vásárlása a valuta erősítésére (inflációhűtés)")
    @app_commands.describe(osszeg="Tartalékbővítésre szánt összeg (min. GDP 1% vagy 25M)")
    async def gold_reserve(self, interaction: discord.Interaction, osszeg: float):
        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            gdp = max(100_000.0, float(country.gdp or 1_000_000.0))
            min_amt = max(25_000_000.0, gdp * 0.01)
            if osszeg < min_amt:
                return await interaction.response.send_message(
                    f"❌ A minimális aranyvásárlási tétel: **{format_currency(min_amt, country.currency_symbol)}**.",
                    ephemeral=True,
                )

            mon = await get_or_create_monetary_state(session, country.id)
            if (mon.gold_reserve_ratio or 0.45) >= 0.95:
                return await interaction.response.send_message(
                    "ℹ️ Az ország arany- és devizatartaléka már elérte a maximumot (`95%`)!",
                    ephemeral=True,
                )

            treasury = float(country.treasury or 0.0)
            if treasury < osszeg:
                return await interaction.response.send_message(
                    f"❌ Nincs elég fedezet! Elérhető: **{format_currency(treasury, country.currency_symbol)}**.",
                    ephemeral=True,
                )

            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1

            # a hatás a kör összes aranyvásárlására számít, így részletekben sem ad többet
            elozo = await _kori_osszeg(session, country.id, rnd, "arany")
            gold_gain = _novekmeny(lambda x: ((x / gdp) ** 0.70) * 0.85, elozo, elozo + osszeg, ARANY_PLAFON)
            if gold_gain <= 0.0:
                return await interaction.response.send_message(
                    f"ℹ️ Ebben a körben már a legnagyobb hatású aranyvásárlást megcsináltad "
                    f"(+{ARANY_PLAFON * 100:.0f} százalékpont fedezet körönként). Nem vontam le semmit, "
                    f"a következő körben vehetsz újra.",
                    ephemeral=True,
                )

            country.treasury = treasury - osszeg
            session.add(KoriBefizetes(country_id=country.id, round_number=rnd, celpont="arany", amount=osszeg))
            old_gold = float(mon.gold_reserve_ratio or 0.45)
            mon.gold_reserve_ratio = round(clamp(old_gold + gold_gain, 0.02, 0.95), 3)

            old_inf = float(mon.inflation_rate or 0.025)
            cool = _novekmeny(lambda x: x / gdp * 0.40, elozo, elozo + osszeg, 0.03)
            mon.inflation_rate = round(max(0.010, old_inf - cool), 4)

            session.add(
                RoundLog(
                    round_number=rnd,
                    country_id=country.id,
                    event_type="GOLD_RESERVE",
                    description=f"Aranytartalék-bővítés ({format_currency(osszeg, country.currency_symbol)}): fedezet {old_gold*100:.1f}% → {mon.gold_reserve_ratio*100:.1f}%",
                )
            )
            await session.commit()

            await interaction.response.send_message(
                f"🪙 **Bővült az aranytartalék: {country.name} ({country.tag})**\n"
                f"• **Befektetett összeg:** `{format_currency(osszeg, country.currency_symbol)}` *(ÉK-t nem fogyaszt)*\n"
                f"• **Aranyfedezet:** `{old_gold * 100:.1f}%` → **`{mon.gold_reserve_ratio * 100:.1f}%`**\n"
                f"• **Infláció:** `{old_inf * 100:.2f}%` → **`{mon.inflation_rate * 100:.2f}%`**"
            )

    # -----------------------------------------------------------------
    # 14. /economy foreign_aid — Külföldi tőkeexport & befolyás
    # -----------------------------------------------------------------
    @app_commands.command(name="foreign_aid", description="Külföldi pénzügyi segély vagy politikai lobbizás (TRADE modifier és PP)")
    @app_commands.autocomplete(cel_tag=country_autocomplete)
    @app_commands.choices(
        tipus=[
            app_commands.Choice(name="💰 Pénzügyi segély / Tőkeexport (85% átér a célországnak)", value="aid"),
            app_commands.Choice(name="🕵️ Külföldi befolyás & lobbizás (100% elégetve, nagyobb bónusz)", value="influence"),
        ]
    )
    async def foreign_aid(
        self,
        interaction: discord.Interaction,
        cel_tag: str,
        tipus: app_commands.Choice[str],
        osszeg: float,
    ):
        async with get_session() as session:
            sender = await self._get_player_country(session, interaction.user.id)
            if not sender:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            target = await session.scalar(select(Country).where(Country.tag == cel_tag.upper()))
            if not target or target.id == sender.id:
                return await interaction.response.send_message("❌ Érvénytelen célország.", ephemeral=True)

            gdp = max(100_000.0, float(sender.gdp or 1_000_000.0))
            min_amt = max(25_000_000.0, gdp * 0.01)
            if osszeg < min_amt:
                return await interaction.response.send_message(
                    f"❌ A minimális összeg: **{format_currency(min_amt, sender.currency_symbol)}**.",
                    ephemeral=True,
                )

            marker = f"[FOREIGN_{target.tag}]"
            existing = await session.scalar(
                select(Modifier).where(
                    Modifier.country_id == sender.id,
                    Modifier.is_active == True,
                    Modifier.name.contains(marker),
                )
            )
            if existing:
                return await interaction.response.send_message(
                    f"⏳ Már van aktív külföldi befolyásod **{target.name} ({target.tag})** felé (lejár: Kör #{existing.expires_round})!",
                    ephemeral=True,
                )

            treasury = float(sender.treasury or 0.0)
            if treasury < osszeg:
                return await interaction.response.send_message(
                    f"❌ Nincs elég fedezet! Elérhető: **{format_currency(treasury, sender.currency_symbol)}**.",
                    ephemeral=True,
                )

            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1

            sender.treasury = treasury - osszeg
            risk_hit = (nz(target.stability, 0.5)) < 0.35

            if tipus.value == "aid":
                delivered = round(osszeg * 0.85, 2)
                target.treasury = float(target.treasury or 0.0) + delivered
                if not risk_hit:
                    target.stability = clamp((nz(target.stability, 0.5)) + 0.015, 0.0, 0.95)
                target_note = f"{target.name} megkapta: `{format_currency(delivered, target.currency_symbol)}` (85%)"
            else:
                target_note = f"100% elköltve {target.name} politikai szférájában"

            ratio = osszeg / gdp
            is_aid = tipus.value == "aid"
            base_trade = min(0.05 if is_aid else 0.08, ratio * (0.9 if is_aid else 1.4))
            trade_gain = round(base_trade * (0.5 if risk_hit else 1.0), 4)

            session.add(
                Modifier(
                    country_id=sender.id,
                    name=f"Külföldi befolyás: {target.tag} {marker}",
                    modifier_type="TRADE",
                    value=trade_gain,
                    description=f"Külföldi tőkeexport / befolyás ({target.tag})",
                    applied_round=rnd,
                    expires_round=rnd + 4,
                    is_active=True,
                )
            )

            pp_note = ""
            # a PP az összeggel nő (a GDP 2%-ánál teljes), és körönként összesen legfeljebb SEGELY_PP_PLAFON
            pp_val = (10.0 if is_aid else 20.0) * (0.5 if risk_hit else 1.0) * min(1.0, ratio / 0.02)
            eddigi_pp = await _kori_osszeg(session, sender.id, rnd, "segely_pp")
            pp_val = round(max(0.0, min(pp_val, SEGELY_PP_PLAFON - eddigi_pp)), 1)
            if pp_val > 0:
                session.add(KoriBefizetes(country_id=sender.id, round_number=rnd, celpont="segely_pp", amount=pp_val))
            try:
                from cogs.internal_affairs import get_or_create_political_profile
                pol = await get_or_create_political_profile(session, sender.id)
                if hasattr(pol, "political_power"):
                    pol.political_power = clamp((pol.political_power or 50.0) + pp_val, 0.0, 200.0)
                    pp_note = (f" | `+{pp_val:.0f} PP`" if pp_val > 0
                               else f" | PP nem jár, ebben a körben már megkaptad a segélyekből járó {SEGELY_PP_PLAFON:.0f} PP-t")
            except Exception:
                pass

            session.add_all([
                RoundLog(
                    round_number=rnd,
                    country_id=sender.id,
                    event_type="FOREIGN_AID",
                    description=f"Külföldi művelet ({tipus.value}) → {target.tag}: {format_currency(osszeg, sender.currency_symbol)}",
                ),
                RoundLog(
                    round_number=rnd,
                    country_id=target.id,
                    event_type="FOREIGN_AID",
                    description=f"Beérkező külföldi művelet ({tipus.value}) <- {sender.tag}: {target_note}",
                ),
            ])
            await session.commit()

            risk_txt = " ⚠️ *(Instabil célország miatt felezett hozam!)*" if risk_hit else ""
            await interaction.response.send_message(
                f"🌐 **Tőkeexport: {sender.name} ({sender.tag}) → {target.name} ({target.tag})**\n"
                f"• **Típus:** {tipus.name} | **Költött összeg:** `{format_currency(osszeg, sender.currency_symbol)}`\n"
                f"• **Hatás:** {target_note}\n"
                f"• **Saját jutalom:** `TRADE {trade_gain:+.2%}` (4 kör){pp_note}{risk_txt}"
            )


async def setup(bot: commands.Bot):
    await bot.add_cog(EconomyActionsCog(bot))
