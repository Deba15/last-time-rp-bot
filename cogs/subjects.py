"""/alattvalo parancsok: gyarmatok és bábállamok kezelése."""
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy import select

from cogs.country import country_autocomplete
from database.engine import get_session
from database.models import Country, GameState, RoundLog
from simulation.subjects import (
    MAX_TRIBUTE, make_subject, release_subject, subject_label, subjects_of,
)
from utils.permissions import gm_only


async def _round(session) -> int:
    gs = await session.scalar(select(GameState).limit(1))
    return gs.current_round if gs else 1


def _subject_line(c: Country) -> str:
    return (f"**{c.name}** ({c.tag}) — {subject_label(c)}, autonómia `{c.autonomy or 0:.0f}/100`, "
            f"adó `{(c.tribute_rate or 0) * 100:.0f}%`")


class SubjectCog(commands.GroupCog, group_name="alattvalo",
                 description="Gyarmatok és bábállamok: adó, autonómia, kiválás"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _mine(self, session, user_id: int) -> Optional[Country]:
        return await session.scalar(select(Country).where(Country.discord_user_id == user_id))

    @app_commands.command(name="lista", description="Egy ország alattvalói és ura")
    @app_commands.autocomplete(orszag=country_autocomplete)
    async def lista(self, interaction: discord.Interaction, orszag: Optional[str] = None):
        async with get_session() as session:
            c = (await session.scalar(select(Country).where(Country.tag == orszag.upper()))
                 if orszag else await self._mine(session, interaction.user.id))
            if not c:
                return await interaction.response.send_message("❌ Nincs ilyen ország, vagy nincs saját országod.",
                                                               ephemeral=True)
            embed = discord.Embed(title=f"{c.name} ({c.tag}) alárendeltségi viszonyai", color=0x8a2b24)
            if c.overlord_id:
                lord = await session.get(Country, c.overlord_id)
                embed.add_field(
                    name="Ura", inline=False,
                    value=f"{lord.name if lord else '?'} ({lord.tag if lord else '?'}) { {'colony': 'gyarmata', 'puppet': 'bábállama'}.get(c.subject_type, 'alattvalója')}\n"
                          f"Autonómia: `{c.autonomy or 0:.0f}/100` · az adóbevétel `{(c.tribute_rate or 0) * 100:.0f}%`-a megy az úrnak",
                )
            subs = sorted(await subjects_of(session, c.id), key=lambda s: -(s.total_population or 0))
            if subs:
                lines = [_subject_line(s) for s in subs]
                text = "\n".join(lines)
                if len(text) > 1000:
                    text = "\n".join(lines[:12]) + f"\n… és még {len(lines) - 12}"
                embed.add_field(name=f"Alattvalók ({len(subs)})", value=text, inline=False)
            if not c.overlord_id and not subs:
                embed.description = "Független ország, nincsenek alattvalói."
            await interaction.response.send_message(embed=embed)

    @app_commands.command(name="fuggetlenseg",
                          description="Kiválás az úr fennhatósága alól (100 autonómiánál békésen, előtte háborúval)")
    async def fuggetlenseg(self, interaction: discord.Interaction):
        from cogs.war import War, WarParticipant, add_subjects_to_war
        async with get_session() as session:
            me = await self._mine(session, interaction.user.id)
            if not me or not me.overlord_id:
                return await interaction.response.send_message("❌ Az országod nem alattvaló.", ephemeral=True)
            lord = await session.get(Country, me.overlord_id)
            rnd = await _round(session)
            if (me.autonomy or 0) >= 100:
                release_subject(me)
                session.add(RoundLog(round_number=rnd, country_id=me.id, event_type="SUBJECT_INDEPENDENCE",
                                     description=f"{me.name} békésen kivált {lord.name} fennhatósága alól."))
                await session.commit()
                return await interaction.response.send_message(
                    f"🏳️ **{me.name}** kikiáltotta függetlenségét. Az autonómiája elérte a 100-at, "
                    f"így {lord.name} háború nélkül elengedi.")
            war = War(name=f"{me.name} függetlenségi háborúja", attacker_id=me.id, defender_id=lord.id,
                      casus_belli="Függetlenségi háború", status="active", battle_turn=0, started_round=rnd,
                      min_turn_minutes=60, key_battles_enabled=True)
            session.add(war)
            await session.flush()
            session.add_all([
                WarParticipant(war_id=war.id, country_id=me.id, side="attacker", is_leader=True),
                WarParticipant(war_id=war.id, country_id=lord.id, side="defender", is_leader=True),
            ])
            joined = await add_subjects_to_war(session, war, me, lord)
            session.add(RoundLog(round_number=rnd, country_id=me.id, event_type="WAR_DECLARED",
                                 description=f"{me.name} fellázadt {lord.name} ellen (függetlenségi háború)."))
            await session.commit()
            await interaction.response.send_message(
                f"🔥 **{me.name}** fellázadt {lord.name} ellen! Az autonómia csak `{me.autonomy or 0:.0f}/100` volt, "
                f"ezért fegyverrel kell kivívni a függetlenséget (`#{war.id}` háború). Ha a felkelők nyernek, "
                f"bármilyen békével függetlenek lesznek; ha veszítenek, az autonómiájuk nullára esik."
                + (f"\nAz úr oldalán belépett: {joined}" if joined else ""))

    @app_commands.command(name="felszabadit", description="Saját alattvaló szabadon engedése")
    @app_commands.autocomplete(alattvalo=country_autocomplete)
    async def felszabadit(self, interaction: discord.Interaction, alattvalo: str):
        async with get_session() as session:
            me = await self._mine(session, interaction.user.id)
            sub = await session.scalar(select(Country).where(Country.tag == alattvalo.upper()))
            if not me or not sub or sub.overlord_id != me.id:
                return await interaction.response.send_message("❌ Ez az ország nem a te alattvalód.", ephemeral=True)
            release_subject(sub)
            session.add(RoundLog(round_number=await _round(session), country_id=sub.id, event_type="SUBJECT_RELEASED",
                                 description=f"{me.name} szabadon engedte {sub.name} országát."))
            await session.commit()
            await interaction.response.send_message(f"🕊️ {me.name} szabadon engedte **{sub.name}** országát.")

    @app_commands.command(name="ado", description="Egy alattvaló adójának beállítása (0–50%)")
    @app_commands.autocomplete(alattvalo=country_autocomplete)
    async def ado(self, interaction: discord.Interaction, alattvalo: str, szazalek: app_commands.Range[int, 0, 50]):
        async with get_session() as session:
            me = await self._mine(session, interaction.user.id)
            sub = await session.scalar(select(Country).where(Country.tag == alattvalo.upper()))
            if not me or not sub or sub.overlord_id != me.id:
                return await interaction.response.send_message("❌ Ez az ország nem a te alattvalód.", ephemeral=True)
            old = sub.tribute_rate or 0
            sub.tribute_rate = min(MAX_TRIBUTE, szazalek / 100)
            await session.commit()
            note = " A magasabb adó gyorsítja az autonómia növekedését." if sub.tribute_rate > old else ""
            await interaction.response.send_message(
                f"💰 {sub.name} adója: `{old * 100:.0f}%` → `{sub.tribute_rate * 100:.0f}%`.{note}")

    @app_commands.command(name="beallit", description="[GM] Ország alárendelése, vagy a viszony módosítása")
    @app_commands.autocomplete(alattvalo=country_autocomplete, ur=country_autocomplete)
    @app_commands.choices(tipus=[
        app_commands.Choice(name="Gyarmat", value="colony"),
        app_commands.Choice(name="Báb", value="puppet"),
        app_commands.Choice(name="Felszabadítás (független lesz)", value="release"),
    ])
    @gm_only()
    async def beallit(self, interaction: discord.Interaction, alattvalo: str, tipus: app_commands.Choice[str],
                      ur: Optional[str] = None, autonomia: Optional[app_commands.Range[int, 0, 100]] = None,
                      ado_szazalek: Optional[app_commands.Range[int, 0, 50]] = None):
        async with get_session() as session:
            sub = await session.scalar(select(Country).where(Country.tag == alattvalo.upper()))
            if not sub:
                return await interaction.response.send_message("❌ Nincs ilyen ország.", ephemeral=True)
            if tipus.value == "release":
                release_subject(sub)
                await session.commit()
                return await interaction.response.send_message(f"🕊️ **[GM]** {sub.name} független lett.")
            lord = (await session.scalar(select(Country).where(Country.tag == ur.upper()))) if ur else (
                await session.get(Country, sub.overlord_id) if sub.overlord_id else None)
            if not lord or lord.id == sub.id:
                return await interaction.response.send_message("❌ Adj meg érvényes urat.", ephemeral=True)
            if lord.overlord_id == sub.id:
                return await interaction.response.send_message("❌ Egy ország nem lehet a saját urának ura.",
                                                               ephemeral=True)
            make_subject(sub, lord, tipus.value,
                         autonomy=autonomia if autonomia is not None else (sub.autonomy or 0),
                         tribute=ado_szazalek / 100 if ado_szazalek is not None else None)
            await session.commit()
            await interaction.response.send_message(f"🔗 **[GM]** {_subject_line(sub)}, ura: {lord.name}.")


async def setup(bot: commands.Bot):
    await bot.add_cog(SubjectCog(bot))
