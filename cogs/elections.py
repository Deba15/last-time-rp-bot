"""/valasztas: pártok, választások, kampány, előrehozott választás, pártalapítás és GM-jóváhagyás."""
import json
from typing import List, Optional

import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy import select

from database.engine import get_session
from database.models import Country, Election, GameState, PoliticalParty, RoundLog
from simulation.elections import (ANNOUNCED, NO_ELECTION_GOVS, PENDING, announce, campaign_gain, egypart,
                                  egypartrendszer, elections_possible, game_year, get_parties, get_system, ideology_name, normalize, shift_support)
from simulation.politika_1921 import IDEOLOGIES
from simulation.utils import clamp
from utils.permissions import gm_only
from cogs.country import country_autocomplete
from utils.formatters import format_currency

EARLY_PP = 40.0
FOUND_PP = 25.0
START_SUPPORT = 2.0
IDEO_CHOICES = [app_commands.Choice(name=v[0], value=k) for k, v in IDEOLOGIES.items()]


def _bar(share: float, width: int = 14) -> str:
    n = int(round(share / 100 * width))
    return "█" * n + "░" * (width - n)


def _party_match(p, part: str) -> bool:
    """A listából választott párt (id) vagy kézzel beírt rövidítés/név."""
    q = (part or "").strip().lower()
    return str(p.id) == q or (p.short or "").lower() == q or (p.name or "").lower() == q


async def _own_country(session, user_id: int) -> Optional[Country]:
    return await session.scalar(select(Country).where(Country.discord_user_id == user_id))


async def _country_by_tag(session, tag: str) -> Optional[Country]:
    return await session.scalar(select(Country).where(Country.tag == (tag or "").upper().strip()))


async def _profile(session, country_id: int):
    from cogs.internal_affairs import get_or_create_political_profile  # betöltési sorrend miatt itt
    return await get_or_create_political_profile(session, country_id)


def _result_embed(country: Country, el: Election, title: str, color: discord.Color,
                  usa_adat: Optional[dict] = None, okok: Optional[List[str]] = None) -> discord.Embed:
    rows = json.loads(el.results_json or "[]")
    gov = set(json.loads(el.government_json or "[]"))
    egyseg = "képviselőházi hely" if usa_adat is not None else "mandátum"
    lines = [f"`{_bar(r['share'])}` **{r['share']:.1f}%** · {r['seats']} {egyseg} · {r['name']}"
             + (" — **kormány**" if r["party_id"] in gov and usa_adat is None else "") for r in rows[:12]]
    e = discord.Embed(title=title, description="\n".join(lines) or "Nincs eredmény.", color=color)
    e.add_field(name="Részvétel", value=f"{el.turnout * 100:.0f}%")
    e.add_field(name="Választás", value=f"{el.year}, {el.kind}" + ("" if el.kind.endswith("választás") else " választás"))
    govn = [r["name"] or r["short"] for r in rows if r["party_id"] in gov]
    if usa_adat is not None:
        from simulation.usa_valasztas import osszefoglalo
        nevek = {r["short"]: r["name"] for r in rows}
        for sor in osszefoglalo(usa_adat, nevek):
            nev, _, ertek = sor.partition(": ")
            e.add_field(name=nev, value=ertek[:1024], inline=False)
        e.add_field(name="Az elnök pártja", value=" – ".join(govn) or "—", inline=False)
    else:
        e.add_field(name="Kormány", value=" – ".join(govn) or "nincs többség", inline=False)
    if okok:
        e.add_field(name="Mi befolyásolta", value="\n".join(f"• {o}" for o in okok)[:1024], inline=False)
    e.set_footer(text=f"{country.name} ({country.tag})")
    return e


async def _okok(session, el: Election) -> List[str]:
    """A választás körében rögzített tényezők; a régi választásokhoz nincs ilyen."""
    d = await session.scalar(select(RoundLog.data).where(
        RoundLog.country_id == el.country_id, RoundLog.round_number == el.round_number,
        RoundLog.event_type == "ELECTION_FACTORS").order_by(RoundLog.id.desc()).limit(1))
    return (d or {}).get("okok", [])


async def _usa_adat(session, country: Country, el: Election) -> Optional[dict]:
    if country.tag != "USA":
        return None
    from simulation.usa_valasztas import reszletek
    return await reszletek(session, el)


async def party_autocomplete(interaction: discord.Interaction, current: str) -> List[app_commands.Choice[str]]:
    """A választott ország (vagy a saját ország) pártjai."""
    tag = getattr(interaction.namespace, "orszag", None)
    async with get_session() as session:
        c = await _country_by_tag(session, tag) if tag else await _own_country(session, interaction.user.id)
        if not c:
            return []
        out = []
        for p in await get_parties(session, c.id):
            label = f"{p.name} ({p.short}) – {p.support:.1f}%" + (" [betiltva]" if p.is_banned else "")
            if current.lower() in label.lower():
                out.append(app_commands.Choice(name=label[:100], value=str(p.id)))
        return out[:25]


class ElectionsCog(commands.GroupCog, group_name="valasztas", description="Pártok és választások"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        super().__init__()

    # ---------------------------------------------------------------- mindenki
    @app_commands.command(name="info", description="Egy ország pártjai, parlamentje és a következő választás")
    @app_commands.describe(orszag="Ország (üresen: a sajátod)")
    @app_commands.autocomplete(orszag=country_autocomplete)
    async def info(self, interaction: discord.Interaction, orszag: Optional[str] = None):
        async with get_session() as session:
            c = await _country_by_tag(session, orszag) if orszag else await _own_country(session, interaction.user.id)
            if not c:
                return await interaction.response.send_message("❌ Nincs ilyen ország, vagy nincs hozzád rendelt ország.", ephemeral=True)
            system = await get_system(session, c.id)
            parties = await get_parties(session, c.id)
            prof = await _profile(session, c.id)
            e = discord.Embed(title=f"{c.name}: pártok és választások",
                              description=system.regime if system and system.regime else "", color=discord.Color.dark_gold())
            if elections_possible(c, system):
                nxt = system.next_election_year
                year = await game_year(session)
                when = (f"{nxt}" + (" (előrehozott)" if system.early_kind else "")) if nxt else "eredmény jóváhagyásra vár"
                if nxt and nxt <= year:
                    when += " — ennek a körnek a végén"
                e.add_field(name="Következő választás", value=when)
                e.add_field(name="Rendszer", value=f"{system.system}, {system.seats_total} mandátum, {system.cycle_years} évente")
                if system.suffrage:
                    e.add_field(name="Választójog", value=system.suffrage)
                lines = []
                for p in parties:
                    if p.is_banned:
                        lines.append(f"~~{p.name}~~ (betiltva)")
                        continue
                    lines.append(f"`{_bar(p.support)}` **{p.support:.1f}%**"
                                 + (f" · {p.seats} mandátum" if p.seats else "")
                                 + f" · {p.name} ({ideology_name(p.ideology)})" + (" — **kormány**" if p.in_government else ""))
                e.add_field(name="Pártok (mostani támogatottság)", value="\n".join(lines)[:1024] or "nincs", inline=False)
                if c.tag == "USA":
                    from simulation.usa_valasztas import szenatus_osszetetel, elnokvalasztasi_ev, SZENATUS
                    nevek = {p.short: p.name for p in parties}
                    szen = await szenatus_osszetetel(session)
                    e.add_field(name="Szenátus", value=", ".join(f"{nevek.get(k, k)}: {v}" for k, v in
                                                               sorted(szen.items(), key=lambda x: -x[1])) + f" (összesen {SZENATUS})", inline=False)
                    kov = next(y for y in range(year, year + 5) if elnokvalasztasi_ev(y))
                    e.add_field(name="Következő elnökválasztás", value=str(kov))
            else:
                e.add_field(name="Választás", value="Ebben az országban nincs versengő választás.", inline=False)
                allampart = egypart(c, system, parties)
                if allampart:
                    tiltott = ", ".join(p.name for p in parties if p.is_banned)
                    e.add_field(name="Állampárt", value=f"{allampart.name} ({ideology_name(allampart.ideology)})"
                                + (f", {allampart.seats} hely" if allampart.seats else ""), inline=False)
                    if tiltott:
                        e.add_field(name="Betiltott pártok", value=tiltott[:1024], inline=False)
                else:
                    e.add_field(name="Kormányzó erő", value=prof.ruling_party or "—", inline=False)
            from utils.arculat import arculat, diszit
            fajlok = diszit(e, await arculat(session, c))
            await interaction.response.send_message(embed=e, files=fajlok)

    @app_commands.command(name="eredmenyek", description="Egy ország legutóbbi választásainak eredménye")
    @app_commands.autocomplete(orszag=country_autocomplete)
    async def eredmenyek(self, interaction: discord.Interaction, orszag: Optional[str] = None):
        async with get_session() as session:
            c = await _country_by_tag(session, orszag) if orszag else await _own_country(session, interaction.user.id)
            if not c:
                return await interaction.response.send_message("❌ Nincs ilyen ország.", ephemeral=True)
            el = await session.scalar(select(Election).where(Election.country_id == c.id, Election.status == ANNOUNCED)
                                      .order_by(Election.id.desc()).limit(1))
            if not el:
                return await interaction.response.send_message(f"{c.name}: még nem volt választás a játékban.", ephemeral=True)
            await interaction.response.send_message(embed=_result_embed(c, el, f"Választás {el.year}: {c.name}", discord.Color.blue(),
                                                                        await _usa_adat(session, c, el), await _okok(session, el)))

    @app_commands.command(name="tenyezok", description="Mi erősíti és gyengíti most a pártokat: belső és külső tényezők")
    @app_commands.describe(orszag="Ország (üresen: a sajátod)")
    @app_commands.autocomplete(orszag=country_autocomplete)
    async def tenyezok(self, interaction: discord.Interaction, orszag: Optional[str] = None):
        from simulation.valasztasi_tenyezok import BELSO, KULSO, _pont, helyzet, leiras
        await interaction.response.defer()
        async with get_session() as session:
            c = await _country_by_tag(session, orszag) if orszag else await _own_country(session, interaction.user.id)
            system = c and await get_system(session, c.id)
            if not c or not elections_possible(c, system):
                return await interaction.followup.send("❌ Nincs ilyen ország, vagy nincs benne versengő választás.")
            gs = await session.scalar(select(GameState).limit(1))
            most = bool(system.next_election_year and system.next_election_year <= await game_year(session))
            parties = await get_parties(session, c.id, include_banned=False)
            hatasok, valt = await helyzet(session, c, parties, gs.current_round if gs else 0, most)
            e = discord.Embed(title=f"🗳️ {c.name}: mi mozgatja a választókat", color=discord.Color.dark_gold(),
                              description="Ha most zárulna a kör. A számok százalékpontok.")
            for oldal, cim in ((BELSO, "🏠 Belső tényezők"), (KULSO, "🌍 Külső tényezők")):
                sorok = [x for x in (leiras(h, parties) for h in hatasok if h.oldal == oldal) if x]
                e.add_field(name=cim, value="\n".join(f"• {x}" for x in sorok)[:1024] or "nincs", inline=False)
            e.add_field(name="Várható változás", inline=False, value="\n".join(
                f"**{_pont(valt[p.id])}** · {p.name} ({p.support:.1f}%)" + (" — kormány" if p.in_government else "")
                for p in sorted(parties, key=lambda p: -valt[p.id]))[:1024] or "nincs párt")
            alja = "Ennek a körnek a végén választás lesz, ezért minden erősebben hat. " if most else ""
            if c.tag == "USA":
                alja += "A gazdaság, a stabilitás és a belügyek az elnökválasztásnál számítanak: /valasztas elnok_allas. "
            e.set_footer(text=alja + "A kampány és kis véletlen ezen felül mozdít.")
            await interaction.followup.send(embed=e)

    # ---------------------------------------------------------------- játékos
    @app_commands.command(name="kampany", description="Kampányt finanszírozol egy pártnak a saját országodban (körönként pártonként egyszer)")
    @app_commands.describe(part="A támogatott párt", osszeg="Kampányköltség a kincstárból")
    @app_commands.autocomplete(part=party_autocomplete)
    async def kampany(self, interaction: discord.Interaction, part: str, osszeg: float):
        async with get_session() as session:
            c = await _own_country(session, interaction.user.id)
            if not c:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)
            system = await get_system(session, c.id)
            if not elections_possible(c, system):
                return await interaction.response.send_message("❌ Az országodban nincs versengő választás.", ephemeral=True)
            parties = await get_parties(session, c.id)
            target = next((p for p in parties if _party_match(p, part)), None)
            if not target or target.is_banned:
                return await interaction.response.send_message("❌ Válassz egy nem betiltott pártot a listából.", ephemeral=True)
            if osszeg <= 0 or osszeg > (c.treasury or 0):
                return await interaction.response.send_message("❌ Az összegnek pozitívnak kell lennie, és nem lehet több a kincstárnál.", ephemeral=True)
            from database.models import GameState
            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 0
            if target.last_campaign_round == rnd:
                return await interaction.response.send_message("❌ Ennek a pártnak ebben a körben már finanszíroztál kampányt.", ephemeral=True)
            gain = campaign_gain(osszeg, float(c.gdp or 0))
            before = target.support
            c.treasury = (c.treasury or 0) - osszeg
            shift_support(parties, target, gain)
            target.last_campaign_round = rnd
            session.add(RoundLog(round_number=rnd, country_id=c.id, event_type="CAMPAIGN",
                                 description=f"Kampány: {target.name}, {osszeg:,.0f}"))
            await session.commit()
            sym = c.currency_symbol or "$"
            await interaction.response.send_message(
                f"📣 Kampány: **{target.name}**. Költség: {format_currency(osszeg, sym)}. "
                f"Támogatottság: {before:.1f}% → **{target.support:.1f}%**.")

    @app_commands.command(name="elorehozott", description=f"Előrehozott választás kiírása a kör végére ({EARLY_PP:.0f} PP)")
    async def elorehozott(self, interaction: discord.Interaction):
        async with get_session() as session:
            c = await _own_country(session, interaction.user.id)
            if not c:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)
            system = await get_system(session, c.id)
            if not elections_possible(c, system):
                return await interaction.response.send_message("❌ Az országodban nincs versengő választás.", ephemeral=True)
            year = await game_year(session)
            if not system.next_election_year:
                return await interaction.response.send_message("❌ A legutóbbi választás eredménye még jóváhagyásra vár.", ephemeral=True)
            if system.next_election_year <= year:
                return await interaction.response.send_message("❌ Ennek a körnek a végén már úgyis választás lesz.", ephemeral=True)
            if system.last_election_year and system.last_election_year >= year:
                return await interaction.response.send_message("❌ Az idén már volt választás.", ephemeral=True)
            prof = await _profile(session, c.id)
            if (prof.political_power or 0) < EARLY_PP:
                return await interaction.response.send_message(f"❌ Ehhez {EARLY_PP:.0f} PP kell (most: {prof.political_power:.0f}).", ephemeral=True)
            prof.political_power -= EARLY_PP
            system.next_election_year = year
            system.early_kind = "előrehozott"
            await session.commit()
            await interaction.response.send_message(f"🗳️ **{c.name}** előrehozott választást írt ki. A szavazás ennek a körnek a végén lesz.")

    @app_commands.command(name="part_alapitas", description=f"Új párt alapítása az országodban ({FOUND_PP:.0f} PP, {START_SUPPORT:.0f}%-ról indul)")
    @app_commands.describe(nev="A párt neve", ideologia="Irányzat", rovidites="Rövidítés (pl. MSZDP)")
    @app_commands.choices(ideologia=IDEO_CHOICES)
    async def part_alapitas(self, interaction: discord.Interaction, nev: str, ideologia: app_commands.Choice[str],
                            rovidites: Optional[str] = None):
        async with get_session() as session:
            c = await _own_country(session, interaction.user.id)
            if not c:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)
            if (c.government_type or "").lower() in NO_ELECTION_GOVS:
                return await interaction.response.send_message("❌ Egypártrendszerben nem lehet új pártot alapítani.", ephemeral=True)
            system = await get_system(session, c.id)
            if not elections_possible(c, system):
                return await interaction.response.send_message("❌ Az országodban nincs versengő választás.", ephemeral=True)
            parties = await get_parties(session, c.id)
            nev = nev.strip()[:80]
            if any(p.name.lower() == nev.lower() for p in parties):
                return await interaction.response.send_message("❌ Már van ilyen nevű párt.", ephemeral=True)
            prof = await _profile(session, c.id)
            if (prof.political_power or 0) < FOUND_PP:
                return await interaction.response.send_message(f"❌ Ehhez {FOUND_PP:.0f} PP kell (most: {prof.political_power:.0f}).", ephemeral=True)
            from database.models import GameState
            gs = await session.scalar(select(GameState).limit(1))
            prof.political_power -= FOUND_PP
            short = (rovidites or "".join(w[0] for w in nev.split() if w[:1].isalpha())).strip()[:12].upper()
            p = PoliticalParty(country_id=c.id, short=short, name=nev, ideology=ideologia.value, support=0.0,
                               founded_round=gs.current_round if gs else 0, founder_discord_id=str(interaction.user.id))
            session.add(p)
            await session.flush()
            parties.append(p)
            shift_support(parties, p, START_SUPPORT)
            await session.commit()
            await interaction.response.send_message(
                f"🎉 {c.name} politikai életében új párt alakult: **{nev}** ({short}, {ideologia.name.split(' (')[0].lower()}). "
                f"Induló támogatottság: {p.support:.1f}%.")

    # ---------------------------------------------------------------- amerikai elnökválasztás
    @app_commands.command(name="elnok_allas", description="USA: hogy állnak az elnökjelöltek, ha ma választanának")
    async def elnok_allas(self, interaction: discord.Interaction):
        from simulation import usa_valasztas as U
        async with get_session() as session:
            c = await _country_by_tag(session, "USA")
            parties = await get_parties(session, c.id) if c else []
            if not c or not elections_possible(c, await get_system(session, c.id)):
                return await interaction.response.send_message("❌ Az Egyesült Államokban most nincs versengő választás.", ephemeral=True)
            m = await U.allas(session, c, parties, U.kov_elnokvalasztas(await game_year(session)))
        nevek = {p.short: p.name for p in parties}
        sorok = [f"`{_bar(n * 100 / U.OSSZES_ELEKTOR)}` **{n}** elektor · {m['nepszavazat'].get(p, 0):.1f}% · {U.jelolt_nev(m, p, nevek)}"
                 for p, n in sorted(m["elektor"].items(), key=lambda x: -x[1])]
        e = discord.Embed(title=f"🗳️ Elnökválasztás {m['ev']}: mostani állás", description="\n".join(sorok), color=discord.Color.blue())
        hat = [f"{t.nev} ({U.terulet_nev(t.terulet)}): {nevek.get(t.part, t.part)} {t.ertek:+.1f}" for t in m["tenyezok"]]
        if hat:
            e.add_field(name="Befolyásoló tényezők", value="\n".join(hat)[:1024], inline=False)
        e.set_footer(text=f"{U.GYOZELEMHEZ} elektor kell a győzelemhez. Térkép a weboldalon, a Választások oldalon.")
        await interaction.response.send_message(embed=e)

    @app_commands.command(name="elnokjelolt", description="USA: elnökjelölt megnevezése, vagy harmadik jelölt indítása egy kisebb párttal")
    @app_commands.describe(part="A jelölt pártja; ha nem a két nagy párt egyike, harmadik jelöltként indul", nev="A jelölt neve",
                           bazis="Harmadik jelöltnél: hol a legerősebb (üresen országos)")
    @app_commands.choices(bazis=[app_commands.Choice(name=n, value=k) for k, n in
                                 (("eszakkelet", "Északkelet"), ("kozepnyugat", "Középnyugat"), ("del", "Dél"), ("nyugat", "Nyugat"))])
    @app_commands.autocomplete(part=party_autocomplete)
    async def elnokjelolt(self, interaction: discord.Interaction, part: str, nev: str,
                          bazis: Optional[app_commands.Choice[str]] = None):
        from simulation import usa_valasztas as U
        async with get_session() as session:
            c = await _own_country(session, interaction.user.id)
            if not c or c.tag != "USA":
                return await interaction.response.send_message("❌ Ezt csak az Egyesült Államok játékosa használhatja.", ephemeral=True)
            target = next((p for p in await get_parties(session, c.id, include_banned=False) if _party_match(p, part)), None)
            if not target or not nev.strip():
                return await interaction.response.send_message("❌ Válassz pártot a listából, és add meg a jelölt nevét.", ephemeral=True)
            ev = U.kov_elnokvalasztas(await game_year(session))
            j = await U.jelolt_beallit(session, ev, target.short, nev, bazis.value if bazis else None)
            uzenet = f"🗳️ Elnökjelölt az {U.ev_es(ev)} választáson: **{discord.utils.escape_markdown(j.nev)}** ({target.name})."
            if target.short not in U.SZINEK:
                uzenet += " Harmadik jelöltként indul" + (f", bázisa: {U.terulet_nev(j.bazis)}." if j.bazis else ".")
            await session.commit()
        await interaction.response.send_message(uzenet, allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="harmadik_visszalep", description="USA: a harmadik elnökjelölt visszalép")
    async def harmadik_visszalep(self, interaction: discord.Interaction):
        from simulation import usa_valasztas as U
        async with get_session() as session:
            c = await _own_country(session, interaction.user.id)
            if not c or c.tag != "USA":
                return await interaction.response.send_message("❌ Ezt csak az Egyesült Államok játékosa használhatja.", ephemeral=True)
            volt = await U.harmadik_torol(session, U.kov_elnokvalasztas(await game_year(session)))
            await session.commit()
        await interaction.response.send_message("🗳️ A harmadik jelölt visszalépett." if volt else "❌ Nincs harmadik jelölt.", ephemeral=not volt)

    # ---------------------------------------------------------------- játékvezető
    @app_commands.command(name="gm_jovahagy", description="[GM] Jóváhagyásra váró választás kihirdetése, ha kell, átírt eredménnyel")
    @app_commands.describe(orszag="Ország", eredmeny='Átírás, pl. "EP:50, MSZDP:20" (a többi párt arányosan osztozik)')
    @app_commands.autocomplete(orszag=country_autocomplete)
    @gm_only()
    async def gm_jovahagy(self, interaction: discord.Interaction, orszag: str, eredmeny: Optional[str] = None):
        async with get_session() as session:
            c = await _country_by_tag(session, orszag)
            el = c and await session.scalar(select(Election).where(Election.country_id == c.id, Election.status == PENDING))
            if not el:
                return await interaction.response.send_message("❌ Ennek az országnak nincs jóváhagyásra váró választása.", ephemeral=True)
            try:
                await announce(session, el, interaction.user.display_name, eredmeny)
            except ValueError as exc:
                return await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            await session.commit()
            e = _result_embed(c, el, f"🗳️ Választás {el.year}: {c.name}", discord.Color.gold(), await _usa_adat(session, c, el),
                              await _okok(session, el))
            from utils.arculat import arculat, diszit
            fajlok = diszit(e, await arculat(session, c))
            await interaction.response.send_message(embed=e, files=fajlok)

    @app_commands.command(name="gm_varolista", description="[GM] Jóváhagyásra váró választások")
    @gm_only()
    async def gm_varolista(self, interaction: discord.Interaction):
        async with get_session() as session:
            els = (await session.scalars(select(Election).where(Election.status == PENDING))).all()
            if not els:
                return await interaction.response.send_message("Nincs jóváhagyásra váró választás.", ephemeral=True)
            lines = []
            for el in els:
                c = await session.get(Country, el.country_id)
                rows = json.loads(el.results_json or "[]")
                top = ", ".join(f"{r['short']} {r['share']:.1f}%" for r in rows[:4])
                lines.append(f"**{c.name} ({c.tag})** {el.year}: {top}")
            await interaction.response.send_message(
                "\n".join(lines)[:1900] + "\n\nKihirdetés: `/valasztas gm_jovahagy`. A következő körzáráskor a bot magától kihirdeti.",
                ephemeral=True)

    @app_commands.command(name="gm_kiir", description="[GM] Választás kiírása egy országban a kör végére")
    @app_commands.autocomplete(orszag=country_autocomplete)
    @gm_only()
    async def gm_kiir(self, interaction: discord.Interaction, orszag: str):
        async with get_session() as session:
            c = await _country_by_tag(session, orszag)
            system = c and await get_system(session, c.id)
            if not c or not elections_possible(c, system):
                return await interaction.response.send_message("❌ Ebben az országban nincs versengő választás.", ephemeral=True)
            system.next_election_year = await game_year(session)
            system.early_kind = "előrehozott"
            await session.commit()
            await interaction.response.send_message(f"🗳️ {c.name}: választás a kör végén.")

    @app_commands.command(name="gm_part", description="[GM] Új párt létrehozása tetszőleges támogatottsággal")
    @app_commands.choices(ideologia=IDEO_CHOICES)
    @app_commands.autocomplete(orszag=country_autocomplete)
    @gm_only()
    async def gm_part(self, interaction: discord.Interaction, orszag: str, nev: str, ideologia: app_commands.Choice[str],
                      tamogatottsag: float, rovidites: Optional[str] = None):
        async with get_session() as session:
            c = await _country_by_tag(session, orszag)
            if not c:
                return await interaction.response.send_message("❌ Nincs ilyen ország.", ephemeral=True)
            parties = await get_parties(session, c.id)
            short = (rovidites or "".join(w[0] for w in nev.split() if w[:1].isalpha())).strip()[:12].upper()
            p = PoliticalParty(country_id=c.id, short=short, name=nev.strip()[:80], ideology=ideologia.value, support=0.0)
            session.add(p)
            await session.flush()
            parties.append(p)
            shift_support(parties, p, clamp(tamogatottsag, 0.0, 90.0))
            await session.commit()
            await interaction.response.send_message(f"✅ {c.name}: új párt, **{p.name}** ({p.support:.1f}%).")

    @app_commands.command(name="gm_tamogatottsag", description="[GM] Egy párt támogatottságának beállítása (a többiek arányosan igazodnak)")
    @app_commands.autocomplete(orszag=country_autocomplete, part=party_autocomplete)
    @gm_only()
    async def gm_tamogatottsag(self, interaction: discord.Interaction, orszag: str, part: str, ertek: float):
        async with get_session() as session:
            c = await _country_by_tag(session, orszag)
            parties = await get_parties(session, c.id) if c else []
            target = next((p for p in parties if _party_match(p, part)), None)
            if not target:
                return await interaction.response.send_message("❌ Válassz pártot a listából.", ephemeral=True)
            ertek = clamp(ertek, 0.0, 95.0)
            others = [p for p in parties if p is not target and not p.is_banned]
            osum = sum(p.support for p in others) or 1.0
            for p in others:
                p.support = p.support * (100.0 - ertek) / osum
            target.support = ertek
            normalize(parties)
            await session.commit()
            await interaction.response.send_message(f"✅ {target.name}: {target.support:.1f}%.")

    @app_commands.command(name="gm_tiltas", description="[GM] Párt betiltása vagy újra engedélyezése")
    @app_commands.autocomplete(orszag=country_autocomplete, part=party_autocomplete)
    @gm_only()
    async def gm_tiltas(self, interaction: discord.Interaction, orszag: str, part: str):
        async with get_session() as session:
            c = await _country_by_tag(session, orszag)
            parties = await get_parties(session, c.id) if c else []
            target = next((p for p in parties if _party_match(p, part)), None)
            if not target:
                return await interaction.response.send_message("❌ Válassz pártot a listából.", ephemeral=True)
            target.is_banned = not target.is_banned
            if target.is_banned:
                target.in_government = False
                target.seats = 0
            else:
                target.support = max(target.support or 0, 1.0)
            normalize(parties)
            await session.commit()
            await interaction.response.send_message(f"✅ {target.name}: " + ("betiltva." if target.is_banned else "újra engedélyezve."))

    @app_commands.command(name="gm_rendszer", description="[GM] Választási rendszer átírása: leírás, választójog, mandátumok, csalás, kormánypárt")
    @app_commands.describe(leiras="A rendszer leírása", valasztojog="Kik szavazhatnak", mandatum="Mandátumok száma",
                           modszer="Hogyan osztják el a mandátumokat", ciklus="Hány évente van választás",
                           csalas="A kormánypártok előnye százalékpontban (0 = tiszta választás)",
                           kormanypart="Ez a párt kormányoz a következő választásig")
    @app_commands.choices(modszer=[app_commands.Choice(name="arányos", value="arányos"),
                                   app_commands.Choice(name="többségi (egyéni kerületek)", value="többségi")])
    @app_commands.autocomplete(orszag=country_autocomplete, kormanypart=party_autocomplete)
    @gm_only()
    async def gm_rendszer(self, interaction: discord.Interaction, orszag: str,
                          leiras: Optional[app_commands.Range[str, 1, 200]] = None,
                          valasztojog: Optional[app_commands.Range[str, 1, 200]] = None,
                          mandatum: Optional[app_commands.Range[int, 1, 5000]] = None,
                          modszer: Optional[app_commands.Choice[str]] = None,
                          ciklus: Optional[app_commands.Range[int, 1, 10]] = None,
                          csalas: Optional[app_commands.Range[float, 0.0, 40.0]] = None,
                          kormanypart: Optional[str] = None):
        async with get_session() as session:
            c = await _country_by_tag(session, orszag)
            system = c and await get_system(session, c.id)
            if not system:
                return await interaction.response.send_message("❌ Nincs ilyen ország, vagy nincs választási rendszere.", ephemeral=True)
            valtozas = []
            for mezo, cimke, ertek in (("regime", "Rendszer", leiras), ("suffrage", "Választójog", valasztojog),
                                       ("seats_total", "Mandátum", mandatum), ("system", "Mandátumelosztás", modszer and modszer.value),
                                       ("cycle_years", "Ciklus (év)", ciklus), ("rigging", "Kormánypárti előny (pont)", csalas)):
                if ertek is not None:
                    setattr(system, mezo, ertek)
                    valtozas.append(f"{cimke}: {ertek}")
            if kormanypart:
                parties = await get_parties(session, c.id)
                uj = next((p for p in parties if _party_match(p, kormanypart) and not p.is_banned), None)
                if not uj:
                    return await interaction.response.send_message("❌ Válassz engedélyezett pártot a listából.", ephemeral=True)
                for p in parties:
                    p.in_government = p is uj
                (await _profile(session, c.id)).ruling_party = (uj.short or uj.name)[:80]
                valtozas.append(f"Kormánypárt: {uj.name}")
            if not valtozas:
                return await interaction.response.send_message("❌ Adj meg legalább egy változtatást.", ephemeral=True)
            await session.commit()
            await interaction.response.send_message(f"✅ {c.name}:\n" + "\n".join(f"• {v}" for v in valtozas))

    @app_commands.command(name="gm_egypart", description="[GM] Egypártrendszer: egy párt kap minden helyet, a többit betiltja")
    @app_commands.describe(part="Az állampárt neve (ha még nincs ilyen, létrejön)", rovidites="Az állampárt rövidítése",
                           letszam="Hány fős a tanács vagy parlament", rendszer="A rendszer leírása a weboldalon",
                           ideologia="Új párt irányzata (üresen: kommunista)")
    @app_commands.choices(ideologia=IDEO_CHOICES)
    @app_commands.autocomplete(orszag=country_autocomplete)
    @gm_only()
    async def gm_egypart(self, interaction: discord.Interaction, orszag: str, part: app_commands.Range[str, 2, 80],
                         rovidites: app_commands.Range[str, 1, 12], letszam: app_commands.Range[int, 1, 5000] = 100,
                         rendszer: app_commands.Range[str, 1, 200] = "Egypártrendszer",
                         ideologia: Optional[app_commands.Choice[str]] = None):
        async with get_session() as session:
            c = await _country_by_tag(session, orszag)
            if not c:
                return await interaction.response.send_message("❌ Nincs ilyen ország.", ephemeral=True)
            if (c.government_type or "").lower() == "democracy":
                return await interaction.response.send_message(
                    f"❌ {c.name} államformája demokrácia. Előbb azt kell átállítani, különben a körzárás újra választást ír ki.",
                    ephemeral=True)
            if await session.scalar(select(Election.id).where(Election.country_id == c.id, Election.status == PENDING)):
                return await interaction.response.send_message(
                    "❌ Van jóváhagyásra váró választás. Előbb azt hirdesd ki: `/valasztas gm_jovahagy`.", ephemeral=True)
            p = await egypartrendszer(session, c, part.strip(), rovidites.strip().upper(),
                                      ideologia.value if ideologia else "komm", letszam, rendszer.strip())
            gs_kor = await session.scalar(select(GameState.current_round).limit(1))
            session.add(RoundLog(round_number=gs_kor or 0, country_id=c.id, event_type="REGIME_CHANGE",
                                 description=f"Egypártrendszer: {p.name}, {letszam} hely"))
            tiltott = [x.name for x in await get_parties(session, c.id) if x.is_banned]
            await session.commit()
            await interaction.response.send_message(
                f"✅ {c.name}: egypártrendszer. Állampárt: **{p.name}** ({p.short}), {letszam} hely."
                + (f"\nBetiltva: {', '.join(tiltott)}."[:1500] if tiltott else ""))


async def setup(bot: commands.Bot):
    await bot.add_cog(ElectionsCog(bot))
