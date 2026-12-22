import asyncio

from simulation.utils import nz
import discord
from discord.ext import commands
from discord import app_commands
from sqlalchemy import select, or_, and_
from sqlalchemy.ext.asyncio import AsyncSession

from database.engine import get_session
from database.models import Country, GameState, Modifier, Treaty
from cogs.country import country_autocomplete
from utils.formatters import format_currency
from utils.audit import send_audit_log
from simulation.utils import clamp


TREATY_CONFIG = {
    "trade": {
        "label": "🤝 Kereskedelmi egyezmény (+2% kereskedelem, +0.5% növekedés)",
        "proposer_mods": [("TRADE", 0.02), ("GROWTH", 0.005)],
        "target_mods": [("TRADE", 0.02), ("GROWTH", 0.005)],
        "break_stability_penalty": 0.0,
    },
    "non_aggression": {
        "label": "🕊️ Megnemtámadási paktum (+1.5% stabilitás)",
        "proposer_mods": [("STABILITY", 0.015)],
        "target_mods": [("STABILITY", 0.015)],
        "break_stability_penalty": -0.03,
    },
    "alliance": {
        "label": "⚔️ Katonai / politikai szövetség (+4% haderő, +1% stabilitás)",
        "proposer_mods": [("MILITARY", 0.04), ("STABILITY", 0.01)],
        "target_mods": [("MILITARY", 0.04), ("STABILITY", 0.01)],
        "break_stability_penalty": -0.04,
    },
    "tech_pact": {
        "label": "🔬 Tudományos és ipari paktum (+4% kutatás, +1% infrastruktúra)",
        "proposer_mods": [("TECH_RESEARCH", 0.04), ("INFRASTRUCTURE", 0.01)],
        "target_mods": [("TECH_RESEARCH", 0.04), ("INFRASTRUCTURE", 0.01)],
        "break_stability_penalty": 0.0,
    },
    "economic_aid": {
        "label": "💰 Gazdasági segélyegyezmény (a fogadó: +1.5% növekedés, +2% infrastruktúra; a küldő: +1.5% kereskedelem, +1% stabilitás)",
        "proposer_mods": [("TRADE", 0.015), ("STABILITY", 0.01)],
        "target_mods": [("GROWTH", 0.015), ("INFRASTRUCTURE", 0.02)],
        "break_stability_penalty": -0.015,
    },
    "custom_rp": {
        "label": "📜 Egyedi RP megállapodás (módosító nélkül)",
        "proposer_mods": [],
        "target_mods": [],
        "break_stability_penalty": -0.01,
    },
}


async def get_active_treaty_between(
    session: AsyncSession,
    country_a_id: int,
    country_b_id: int,
    treaty_type: str | None = None,
) -> Treaty | None:
    """Más modulokból (pl. war.py) is hívható: ellenőrzi, él-e szerződés két ország között."""
    stmt = select(Treaty).where(
        Treaty.is_active == True,
        or_(
            and_(Treaty.country_a_id == country_a_id, Treaty.country_b_id == country_b_id),
            and_(Treaty.country_a_id == country_b_id, Treaty.country_b_id == country_a_id),
        ),
    )
    if treaty_type:
        stmt = stmt.where(Treaty.treaty_type == treaty_type)
    return await session.scalar(stmt)


async def szerzodest_rogzit(session: AsyncSession, ajanlo_id: int, cel_id: int, treaty_type: str, kor: int,
                            idotartam: int | None = None, megjegyzes: str | None = None) -> Treaty:
    """Létrehozza a szerződést és mindkét fél módosítóit (commit nélkül)."""
    cfg = TREATY_CONFIG[treaty_type]
    lejar = (kor + idotartam) if idotartam else None
    treaty = Treaty(country_a_id=ajanlo_id, country_b_id=cel_id, treaty_type=treaty_type, created_round=kor,
                    expires_round=lejar, is_active=True)
    session.add(treaty)
    await session.flush()
    ajanlo, cel = await session.get(Country, ajanlo_id), await session.get(Country, cel_id)
    leiras = (f"[TREATY_ID:{treaty.id}] {cfg['label']} ({ajanlo.tag} ↔ {cel.tag})"
              + (f" | RP: {megjegyzes}" if megjegyzes else ""))
    rovid = cfg["label"].split(" (")[0]
    for kie, masik, modok in ((ajanlo, cel, cfg["proposer_mods"]), (cel, ajanlo, cfg["target_mods"])):
        for tipus, ertek in modok:
            session.add(Modifier(country_id=kie.id, name=f"{rovid}: {masik.name}", modifier_type=tipus, value=ertek,
                                 description=leiras, applied_round=kor, expires_round=lejar, is_active=True))
    return treaty


_AI_ZAR = asyncio.Lock()   # két gyors ajánlatból ne legyen két szerződés


class TreatyProposalView(discord.ui.View):
    def __init__(
        self,
        bot: commands.Bot,
        proposer_id: int,
        proposer_name: str,
        proposer_tag: str,
        target_id: int,
        target_name: str,
        target_tag: str,
        target_user_id: int | None,
        treaty_type: str,
        duration_rounds: int | None,
        rp_note: str | None,
        proposer_user_id: int | None = None,
    ):
        super().__init__(timeout=86400)   # egy napig lehet válaszolni (újraindításkor elvész)
        self.bot = bot
        self.proposer_user_id = proposer_user_id
        self.proposer_id = proposer_id
        self.proposer_name = proposer_name
        self.proposer_tag = proposer_tag
        self.target_id = target_id
        self.target_name = target_name
        self.target_tag = target_tag
        self.target_user_id = target_user_id
        self.treaty_type = treaty_type
        self.duration_rounds = duration_rounds
        self.rp_note = rp_note

    def _can_respond(self, user_id: int) -> bool:
        return self.target_user_id is not None and user_id == self.target_user_id

    async def _ertesit_ajanlot(self, szoveg: str) -> None:
        """Az ajánló játékos DM-et kap a válaszról (ha nem engedi a DM-et, csendben kihagyjuk)."""
        if not self.proposer_user_id:
            return
        try:
            user = self.bot.get_user(self.proposer_user_id) or await self.bot.fetch_user(self.proposer_user_id)
            await user.send(szoveg)
        except (discord.HTTPException, discord.Forbidden, discord.NotFound):
            pass

    @discord.ui.button(label="Elfogad", style=discord.ButtonStyle.success)
    async def accept(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not self._can_respond(interaction.user.id):
            return await interaction.response.send_message(
                "Csak a célország vezetője fogadhatja el ezt az ajánlatot.",
                ephemeral=True,
            )

        cfg = TREATY_CONFIG.get(self.treaty_type)
        if not cfg:
            return await interaction.response.send_message("Ismeretlen szerződéstípus.", ephemeral=True)

        await interaction.response.defer()

        async with get_session() as session:
            if self.treaty_type != "custom_rp":
                existing = await get_active_treaty_between(
                    session, self.proposer_id, self.target_id, self.treaty_type
                )
                if existing:
                    return await interaction.followup.send(
                        f"Már él egy ilyen típusú szerződés a két ország között (ID: {existing.id}).",
                        ephemeral=True,
                    )

            game_state = await session.scalar(select(GameState).limit(1))
            current_round = game_state.current_round if game_state else 0
            treaty = await szerzodest_rogzit(session, self.proposer_id, self.target_id, self.treaty_type,
                                             current_round, self.duration_rounds, self.rp_note)
            await session.commit()
            treaty_id = treaty.id

        for item in self.children:
            item.disabled = True
        label = cfg["label"]
        note_line = f"\n📝 **Megjegyzés:** *{self.rp_note}*" if self.rp_note else ""
        await interaction.edit_original_response(
            content=(
                f"✅ **{self.target_name}** elfogadta a szerződést (ID: `{treaty_id}`): "
                f"**{label}** ({self.proposer_name} ↔ {self.target_name}).{note_line}"
            ),
            view=self,
        )
        await self._ertesit_ajanlot(
            f"✅ **{self.target_name}** elfogadta az ajánlatodat: **{label}** (ID: `{treaty_id}`).{note_line}")
        await send_audit_log(
            self.bot,
            f"🤝 Szerződés megkötve (ID {treaty_id}): {self.proposer_tag} ↔ {self.target_tag}",
            f"Típus: {label}\nIdőtartam: {self.duration_rounds or 'Állandó'} kör{note_line}",
            discord.Color.green(),
        )
        self.stop()

    @discord.ui.button(label="Elutasít", style=discord.ButtonStyle.danger)
    async def reject(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not self._can_respond(interaction.user.id):
            return await interaction.response.send_message(
                "Csak a célország vezetője utasíthatja el ezt az ajánlatot.",
                ephemeral=True,
            )

        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(
            content=f"❌ **{self.target_name}** elutasította **{self.proposer_name}** szerződési ajánlatát.",
            view=self,
        )
        cfg = TREATY_CONFIG.get(self.treaty_type, {"label": self.treaty_type})
        await self._ertesit_ajanlot(f"❌ **{self.target_name}** elutasította az ajánlatodat: **{cfg['label']}**.")
        self.stop()

class DiplomacyCog(commands.GroupCog, group_name="diplomacia"):
    """Diplomacy, financial transfers, and bilateral treaties."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="transfer", description="Pénzátutalás másik országnak a saját kincstárból")
    @app_commands.autocomplete(country_tag=country_autocomplete)
    async def transfer(self, interaction: discord.Interaction, country_tag: str, amount: float, reason: str = "Diplomáciai átutalás"):
        """Transfer funds from sender country's treasury to target country."""
        if amount <= 0:
            return await interaction.response.send_message("Az összegnek nagyobbnak kell lennie 0-nál.", ephemeral=True)

        await interaction.response.defer()
        async with get_session() as session:
            sender = await session.scalar(select(Country).where(Country.discord_user_id == interaction.user.id))
            if not sender:
                return await interaction.followup.send("Nincs hozzád rendelt ország.", ephemeral=True)

            target = await session.scalar(select(Country).where(Country.tag == country_tag.upper()))
            if not target:
                return await interaction.followup.send("A célország nem található.", ephemeral=True)

            if sender.id == target.id:
                return await interaction.followup.send("Saját országodnak nem utalhatsz pénzt.", ephemeral=True)

            if (sender.treasury or 0.0) < amount:
                return await interaction.followup.send(
                    f"Nincs elég pénz a kincstáradban! Elérhető: {format_currency(sender.treasury or 0.0, sender.currency_symbol)}",
                    ephemeral=True,
                )

            sender.treasury = (sender.treasury or 0.0) - amount
            target.treasury = (target.treasury or 0.0) + amount
            await session.commit()

        await send_audit_log(
            self.bot,
            f"💸 Pénzátutalás: {sender.tag} → {target.tag}",
            f"Küldő: {sender.name} ({interaction.user.mention})\nCél: {target.name}\nÖsszeg: {format_currency(amount, sender.currency_symbol)}\nIndok: {reason}",
            discord.Color.gold(),
        )
        embed = discord.Embed(title="💸 Pénzátutalás teljesítve", color=discord.Color.green())
        embed.add_field(name="Küldő", value=f"{sender.name} ({sender.tag})", inline=True)
        embed.add_field(name="Célország", value=f"{target.name} ({target.tag})", inline=True)
        embed.add_field(name="Összeg", value=format_currency(amount, sender.currency_symbol), inline=True)
        embed.add_field(name="Indoklás", value=reason, inline=False)
        await interaction.followup.send(embed=embed)

    @app_commands.command(name="propose", description="Kétoldalú egyezmény ajánlása másik országnak")
    @app_commands.describe(country_tag="Melyik országnak ajánlod?", treaty_type="Az egyezmény fajtája",
                           duration_rounds="Hány körig érvényes (üresen hagyva állandó)",
                           megjegyzes="RP feltételek, amiket a másik fél is lát")
    @app_commands.autocomplete(country_tag=country_autocomplete)
    @app_commands.choices(treaty_type=[
        app_commands.Choice(name="🤝 Kereskedelmi egyezmény (+2% kereskedelem, +0.5% növekedés)", value="trade"),
        app_commands.Choice(name="🕊️ Megnemtámadási paktum (+1.5% stabilitás)", value="non_aggression"),
        app_commands.Choice(name="⚔️ Katonai / politikai szövetség (+4% haderő, +1% stabilitás)", value="alliance"),
        app_commands.Choice(name="🔬 Tudományos és ipari paktum (+4% kutatás, +1% infrastruktúra)", value="tech_pact"),
        app_commands.Choice(name="💰 Gazdasági segélyegyezmény (fogadó: növekedés, infrastruktúra; küldő: kereskedelem, stabilitás)", value="economic_aid"),
        app_commands.Choice(name="📜 Egyedi RP megállapodás (módosító nélkül)", value="custom_rp"),
    ])
    async def propose(
        self,
        interaction: discord.Interaction,
        country_tag: str,
        treaty_type: str,
        duration_rounds: int | None = None,
        megjegyzes: str | None = None,
    ):
        """Propose a bilateral treaty with interactive Accept/Reject buttons."""
        if duration_rounds is not None and duration_rounds <= 0:
            return await interaction.response.send_message("Az időtartamnak pozitív körszámnak kell lennie.", ephemeral=True)

        await interaction.response.defer()
        async with get_session() as session:
            proposer = await session.scalar(select(Country).where(Country.discord_user_id == interaction.user.id))
            if not proposer:
                return await interaction.followup.send("Nincs hozzád rendelt ország.", ephemeral=True)

            target = await session.scalar(select(Country).where(Country.tag == country_tag.upper()))
            if not target:
                return await interaction.followup.send("A célország nem található.", ephemeral=True)

            if proposer.id == target.id:
                return await interaction.followup.send("Saját országoddal nem köthetsz szerződést.", ephemeral=True)

            if not target.discord_user_id:
                return await self._ai_ajanlat(interaction, proposer.id, target.id, treaty_type, duration_rounds, megjegyzes)

            if treaty_type != "custom_rp":
                existing = await get_active_treaty_between(session, proposer.id, target.id, treaty_type)
                if existing:
                    return await interaction.followup.send(
                        f"Már él egy ilyen típusú szerződés **{target.name}** országával (ID: {existing.id}).",
                        ephemeral=True,
                    )

            clean_note = megjegyzes[:250] if megjegyzes else None
            view = TreatyProposalView(
                bot=self.bot,
                proposer_id=proposer.id,
                proposer_name=proposer.name,
                proposer_tag=proposer.tag,
                target_id=target.id,
                target_name=target.name,
                target_tag=target.tag,
                target_user_id=target.discord_user_id,
                treaty_type=treaty_type,
                duration_rounds=duration_rounds,
                rp_note=clean_note,
                proposer_user_id=interaction.user.id,
            )
            cfg = TREATY_CONFIG.get(treaty_type, {"label": treaty_type})
            dur_text = f"{duration_rounds} kör" if duration_rounds else "Állandó"
            note_text = f"\n**RP feltételek:** *{clean_note}*" if clean_note else ""
            szoveg = (f"**{proposer.name} ({proposer.tag})** egyezményt ajánl **{target.name}** országnak!\n"
                      f"**Típus:** {cfg['label']}\n**Időtartam:** {dur_text}{note_text}")
            target_user_id = target.discord_user_id
            celnev = target.name
        # Az ajánlat a célország játékosához megy DM-ben, hogy ő is el tudja fogadni.
        try:
            user = self.bot.get_user(target_user_id) or await self.bot.fetch_user(target_user_id)
            await user.send(f"📜 {szoveg}\nEgy napig tudsz rá válaszolni.", view=view)
        except (discord.HTTPException, discord.Forbidden, discord.NotFound):
            # zárt DM: marad a régi mód, megjelölve itt, ahol a parancsot kiadták
            return await interaction.followup.send(f"📜 <@{target_user_id}>: {szoveg}", view=view)
        await interaction.followup.send(
            f"📨 Elküldtem az ajánlatot **{celnev}** játékosának DM-ben. Ha válaszol, DM-ben szólok.\n{szoveg}",
            ephemeral=True)

    async def _ai_ajanlat(self, interaction: discord.Interaction, ajanlo_id: int, cel_id: int, treaty_type: str,
                          idotartam: int | None, megjegyzes: str | None) -> None:
        """Játékos nélküli ország azonnal válaszol, a simulation/ai_diplomacia.py pontozása szerint."""
        from simulation.ai_diplomacia import KELL, ai_dontes
        if treaty_type != "alliance":
            return await interaction.followup.send(
                "❌ Játékos nélküli (AI) országgal csak katonai szövetséget lehet kötni.", ephemeral=True)
        async with _AI_ZAR, get_session() as session:
            ajanlo, cel = await session.get(Country, ajanlo_id), await session.get(Country, cel_id)
            if await get_active_treaty_between(session, ajanlo_id, cel_id, treaty_type):
                return await interaction.followup.send(f"Már szövetségben vagytok: **{cel.name}**.", ephemeral=True)
            gs = await session.scalar(select(GameState).limit(1))
            kor = gs.current_round if gs else 0
            d = await ai_dontes(session, ajanlo, cel, kor)
            if not d.igen:
                return await interaction.followup.send(
                    f"❌ **{cel.name}** (AI) nem köt szövetséget **{ajanlo.name}** országgal.\n{d.szoveg()}\n"
                    + (f"Összesen {d.pont} pont, {KELL} kellene. Amíg a helyzet nem változik, a válasz is ugyanez." if d.pont > 0 else ""))
            treaty = await szerzodest_rogzit(session, ajanlo_id, cel_id, treaty_type, kor, idotartam,
                                             megjegyzes[:250] if megjegyzes else None)
            tid, nevek = treaty.id, (ajanlo.name, cel.name)
            await session.commit()
        await interaction.followup.send(
            f"⚔️ **{nevek[1]}** (AI) szövetséget kötött **{nevek[0]}** országgal (ID: `{tid}`, "
            f"{f'{idotartam} kör' if idotartam else 'állandó'}).\n{d.szoveg()}\n"
            "Ha téged támadnak meg, magától melléd áll. Ha te támadsz, a GM dönt a belépéséről.")
        await send_audit_log(self.bot, f"⚔️ AI-szövetség: {nevek[0]} ↔ {nevek[1]}", f"{d.pont} pont\n{d.szoveg()}", discord.Color.green())

    @app_commands.command(name="treaties", description="Aktív szerződések listázása")
    async def treaties(self, interaction: discord.Interaction):
        """List active bilateral treaties for the user's country (or all if GM/observer)."""
        await interaction.response.defer()
        async with get_session() as session:
            country = await session.scalar(select(Country).where(Country.discord_user_id == interaction.user.id))
            stmt = select(Treaty).where(Treaty.is_active == True)
            if country:
                stmt = stmt.where(or_(Treaty.country_a_id == country.id, Treaty.country_b_id == country.id))
            treaties = list((await session.execute(stmt)).scalars().all())

            countries_map = {c.id: c for c in (await session.execute(select(Country))).scalars().all()}

            embed = discord.Embed(title="📜 Aktív szerződések", color=discord.Color.blue())
            if not treaties:
                embed.description = "Nincs aktív szerződés."
            else:
                lines = []
                for t in treaties[:20]:
                    ca = countries_map.get(t.country_a_id)
                    cb = countries_map.get(t.country_b_id)
                    na = f"{ca.name} ({ca.tag})" if ca else str(t.country_a_id)
                    nb = f"{cb.name} ({cb.tag})" if cb else str(t.country_b_id)
                    exp = f"Kör #{t.expires_round}" if t.expires_round is not None else "Állandó"
                    cfg = TREATY_CONFIG.get(t.treaty_type)
                    label = cfg["label"] if cfg else t.treaty_type
                    lines.append(f"**ID {t.id}** | {na} ↔ {nb}\n  └ {label} *(Lejárat: {exp})*")
                embed.description = "\n".join(lines)

            await interaction.followup.send(embed=embed)

    @app_commands.command(name="cancel", description="Aktív szerződés felmondása ID alapján")
    async def cancel(self, interaction: discord.Interaction, treaty_id: int):
        """Cancel an active bilateral treaty and deactivate its modifiers."""
        await interaction.response.defer()
        async with get_session() as session:
            country = await session.scalar(select(Country).where(Country.discord_user_id == interaction.user.id))
            if not country:
                return await interaction.followup.send("Nincs hozzád rendelt ország.", ephemeral=True)

            treaty = await session.scalar(select(Treaty).where(Treaty.id == treaty_id, Treaty.is_active == True))
            if not treaty:
                return await interaction.followup.send("Aktív szerződés nem található ezzel az ID-val.", ephemeral=True)

            if country.id not in (treaty.country_a_id, treaty.country_b_id):
                return await interaction.followup.send("Csak a szerződésben részt vevő országok mondhatják fel.", ephemeral=True)

            treaty.is_active = False

            other_id = treaty.country_b_id if treaty.country_a_id == country.id else treaty.country_a_id
            other = await session.scalar(select(Country).where(Country.id == other_id))

            # Összes [TREATY_ID:X] módosító (és a régi formátumú trade módosítók) deaktiválása
            tag_marker = f"[TREATY_ID:{treaty.id}]"
            conditions = [Modifier.description.contains(tag_marker)]
            if treaty.treaty_type == "trade" and other:
                conditions.extend([
                    (Modifier.country_id == country.id) & (Modifier.name == f"Kereskedelmi egyezmény ({other.tag})"),
                    (Modifier.country_id == other.id) & (Modifier.name == f"Kereskedelmi egyezmény ({country.tag})"),
                ])

            mods = (await session.execute(
                select(Modifier).where(Modifier.is_active == True, or_(*conditions))
            )).scalars().all()
            for m in mods:
                m.is_active = False

            cfg = TREATY_CONFIG.get(treaty.treaty_type, {})
            penalty = float(cfg.get("break_stability_penalty", 0.0))
            if penalty < 0:
                country.stability = clamp((nz(country.stability, 0.5)) + penalty, 0.0, 1.0)

            await session.commit()

        penalty_msg = (
            f"\n⚠️ Szerződésszegési presztízsvesztés: `{penalty * 100:.1f}%` stabilitás **{country.tag}** számára."
            if penalty < 0 else ""
        )
        await send_audit_log(
            self.bot,
            f"📜 Szerződés felmondva (ID {treaty_id})",
            f"Felmondó: {country.name} ({country.tag}) — {interaction.user.mention}{penalty_msg}",
            discord.Color.red(),
        )
        await interaction.followup.send(
            f"✅ Felmondva a {treaty_id}. számú szerződés, a hatásai megszűntek.{penalty_msg}"
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(DiplomacyCog(bot))