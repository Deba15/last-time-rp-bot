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
    CONTROL_DURATION, CONTROL_EVENT, MAX_TRIBUTE, active_control_bonus, autonomy_growth,
    dependency_score, make_subject, release_subject, subject_label, subjects_of,
)
from simulation.utils import clamp, nz
from utils.permissions import gm_only

# Bábállam bekebelezésének feltételei
ANNEX_MAX_AUTONOMY = 25.0   # legfeljebb ennyi autonómiájú bábot lehet annektálni
ANNEX_PP_COST = 50.0        # politikai erő ára
ANNEX_STABILITY_COST = 0.03 # az úr stabilitásvesztesége (beolvasztási feszültség)


async def annex_subject(session, sub: Country, lord: Country, rnd: int) -> dict:
    """A báb összes régiója, kincstára és hadereje az úrhoz kerül, a báb megszűnik.
    A báb saját alattvalói az úr közvetlen alattvalói lesznek."""
    from cogs.war import transfer_state_ownership, finalize_country_dissolution
    from cogs.military import MilitaryUnit, MilitaryVariant
    from database.models import State

    states = (await session.scalars(select(State).where(State.country_id == sub.id))).all()
    treasury = max(0.0, float(sub.treasury or 0.0))  # az utolsó régióval a kincstár is átkerül
    gdp_moved = 0.0
    for st in states:
        info = await transfer_state_ownership(session, st, lord, rnd, f"{sub.name} bekebelezése")
        gdp_moved += info.get("transferred_gdp", 0.0)
    if (sub.treasury or 0.0) > 0:  # ha régió nélküli volt
        lord.treasury = float(lord.treasury or 0.0) + float(sub.treasury)
        sub.treasury = 0.0

    # haderő: az alapegységek beolvadnak az úr azonos egységeibe, a saját tervezésű variánsok feloszlanak
    lord_units = {u.unit_code: u for u in (await session.scalars(
        select(MilitaryUnit).where(MilitaryUnit.country_id == lord.id))).all()}
    moved_units = 0
    for u in (await session.scalars(select(MilitaryUnit).where(MilitaryUnit.country_id == sub.id))).all():
        n = (u.active_count or 0) + (u.reserve_count or 0) + (u.training_count or 0)
        moved_units += n
        target = lord_units.get(u.unit_code)
        if target:
            target.active_count = (target.active_count or 0) + (u.active_count or 0)
            target.reserve_count = (target.reserve_count or 0) + (u.reserve_count or 0)
            target.training_count = (target.training_count or 0) + (u.training_count or 0)
            u.active_count = u.reserve_count = u.training_count = 0
        else:
            u.country_id = lord.id
    for v in (await session.scalars(select(MilitaryVariant).where(MilitaryVariant.country_id == sub.id))).all():
        v.active_count = v.reserve_count = v.training_count = 0

    vassals = await subjects_of(session, sub.id)
    for v in vassals:
        v.overlord_id = lord.id
    release_subject(sub)
    await finalize_country_dissolution(session, sub, rnd)
    session.add(RoundLog(round_number=rnd, country_id=lord.id, event_type="SUBJECT_ANNEXED",
                         description=f"{lord.name} bekebelezte bábállamát, {sub.name} országot "
                                     f"({len(states)} régió)."))
    return {"states": len(states), "gdp": gdp_moved, "treasury": treasury,
            "units": moved_units, "vassals": [v.tag for v in vassals]}


class AnnexConfirm(discord.ui.View):
    def __init__(self, user_id: int, sub_id: int, lord_id: int):
        super().__init__(timeout=120)
        self.user_id, self.sub_id, self.lord_id = user_id, sub_id, lord_id

    @discord.ui.button(label="Bekebelezés megerősítése", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            return await interaction.response.send_message("❌ Ezt nem te indítottad.", ephemeral=True)
        self.stop()
        async with get_session() as session:
            sub = await session.get(Country, self.sub_id)
            lord = await session.get(Country, self.lord_id)
            err = await _annex_check(session, sub, lord)
            if err:
                return await interaction.response.edit_message(content=err, view=None)
            from cogs.internal_affairs import get_or_create_political_profile
            pol = await get_or_create_political_profile(session, lord.id)
            pol.political_power = float(pol.political_power or 0.0) - ANNEX_PP_COST
            lord.stability = max(0.0, float(lord.stability or 0.5) - ANNEX_STABILITY_COST)
            name = sub.name
            res = await annex_subject(session, sub, lord, await _round(session))
            await session.commit()
        await interaction.response.edit_message(content="✅ Kész.", view=None)
        extra = f"\nA báb alattvalói mostantól {lord.name} alattvalói: {', '.join(res['vassals'])}." if res["vassals"] else ""
        await interaction.followup.send(
            f"🏴 **{lord.name}** bekebelezte bábállamát, **{name}** országot.\n"
            f"• Átkerült: `{res['states']}` régió, kb. `{res['gdp'] / 1e9:,.2f} Mrd` GDP (90%-os hasznosulással), "
            f"`{res['treasury'] / 1e9:,.2f} Mrd` kincstár, `{res['units']}` katonai egység\n"
            f"• Ár: `-{ANNEX_PP_COST:.0f}` politikai erő, `-{ANNEX_STABILITY_COST * 100:.0f}%` stabilitás{extra}")

    @discord.ui.button(label="Mégse", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            return await interaction.response.send_message("❌ Ezt nem te indítottad.", ephemeral=True)
        self.stop()
        await interaction.response.edit_message(content="Bekebelezés elvetve.", view=None)


async def _annex_check(session, sub: Optional[Country], lord: Optional[Country]) -> Optional[str]:
    """None, ha annektálható; különben a hibaüzenet."""
    from cogs.war import War, WarParticipant
    if not sub or not lord or sub.overlord_id != lord.id or (sub.status or "active") == "dissolved":
        return "❌ Ez az ország nem a te alattvalód."
    if sub.subject_type != "puppet":
        return "❌ Csak bábállamot lehet bekebelezni, gyarmatot nem."
    from simulation.nepszovetseg import mandatum_tiltja
    if await mandatum_tiltja(session, sub, lord):
        return (f"❌ **{sub.name}** népszövetségi mandátum. Bekebelezni csak a Tanács hozzájárulásával lehet: "
                "`/nepszovetseg mandatum`.")
    if (sub.autonomy or 0) > ANNEX_MAX_AUTONOMY:
        return (f"❌ **{sub.name}** autonómiája `{sub.autonomy:.0f}/100`. Bekebelezni csak "
                f"`{ANNEX_MAX_AUTONOMY:.0f}` alatt lehet (alacsonyabb adóval és stabil úrral lassul a növekedése).")
    at_war = await session.scalar(
        select(WarParticipant.id).join(War, War.id == WarParticipant.war_id)
        .where(War.status == "active", WarParticipant.country_id.in_([sub.id, lord.id])).limit(1))
    if at_war:
        return "❌ Háború alatt nem lehet bábot bekebelezni."
    from cogs.internal_affairs import get_or_create_political_profile
    pol = await get_or_create_political_profile(session, lord.id)
    if float(pol.political_power or 0.0) < ANNEX_PP_COST:
        return f"❌ Kevés a politikai erő: `{pol.political_power or 0:.0f}` van, `{ANNEX_PP_COST:.0f}` kell."
    return None


async def _round(session) -> int:
    gs = await session.scalar(select(GameState).limit(1))
    return gs.current_round if gs else 1


def _subject_line(c: Country, dep: Optional[float] = None, delta: Optional[float] = None) -> str:
    extra = f", függőség `{dep:.0f}/100` (`Δ {delta:+.1f}/kör`)" if dep is not None and delta is not None else ""
    return (f"**{c.name}** ({c.tag}) — {subject_label(c)}, autonómia `{nz(c.autonomy, 0.0):.0f}/100`, "
            f"adó `{nz(c.tribute_rate, 0.0) * 100:.0f}%`{extra}")


class SubjectCog(commands.GroupCog, group_name="alattvalo",
                 description="Gyarmatok és bábállamok: adó, autonómia, kiválás"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _mine(self, session, user_id: int) -> Optional[Country]:
        return await session.scalar(select(Country).where(Country.discord_user_id == user_id))

    @app_commands.command(name="lista", description="Egy ország alattvalói és ura")
    @app_commands.autocomplete(orszag=country_autocomplete)
    async def lista(self, interaction: discord.Interaction, orszag: Optional[str] = None):
        from cogs.war import War, WarParticipant
        async with get_session() as session:
            c = (await session.scalar(select(Country).where(Country.tag == orszag.upper()))
                 if orszag else await self._mine(session, interaction.user.id))
            if not c:
                return await interaction.response.send_message("❌ Nincs ilyen ország, vagy nincs saját országod.",
                                                               ephemeral=True)
            rnd = await _round(session)
            at_war = set((await session.scalars(
                select(WarParticipant.country_id).join(War, War.id == WarParticipant.war_id)
                .where(War.status == "active")
            )).all())
            embed = discord.Embed(title=f"{c.name} ({c.tag}) alárendeltségi viszonyai", color=0x8a2b24)
            if c.overlord_id:
                lord = await session.get(Country, c.overlord_id)
                if lord:
                    bonus = await active_control_bonus(session, c.id, lord.id, rnd)
                    dep = dependency_score(c, lord, bonus)
                    delta = autonomy_growth(c, lord, lord.id in at_war, 1.0, bonus)
                    info_line = (f"Autonómia: `{nz(c.autonomy, 0.0):.0f}/100` (`Δ {delta:+.1f}/kör`) · "
                                 f"függőség `{dep:.0f}/100` · az adóbevétel `{nz(c.tribute_rate, 0.0) * 100:.0f}%`-a megy az úrnak")
                else:
                    info_line = (f"Autonómia: `{nz(c.autonomy, 0.0):.0f}/100` · "
                                 f"az adóbevétel `{nz(c.tribute_rate, 0.0) * 100:.0f}%`-a megy az úrnak")
                embed.add_field(
                    name="Ura", inline=False,
                    value=f"{lord.name if lord else '?'} ({lord.tag if lord else '?'}) { {'colony': 'gyarmata', 'puppet': 'bábállama'}.get(c.subject_type, 'alattvalója')}\n"
                          f"{info_line}",
                )
            subs = sorted(await subjects_of(session, c.id), key=lambda s: -(s.total_population or 0))
            if subs:
                lines = []
                for s in subs:
                    bonus = await active_control_bonus(session, s.id, c.id, rnd)
                    dep = dependency_score(s, c, bonus)
                    delta = autonomy_growth(s, c, c.id in at_war, 1.0, bonus)
                    lines.append(_subject_line(s, dep, delta))
                # egy mezőbe legfeljebb 1024, az egész embedbe 6000 karakter fér
                mezok, hossz = [""], 0
                for n, sor in enumerate(lines):
                    if hossz + len(sor) > 5000:
                        mezok[-1] += f"\n… és még {len(lines) - n}"
                        break
                    if len(mezok[-1]) + len(sor) > 980:
                        mezok.append("")
                    mezok[-1] += ("\n" if mezok[-1] else "") + sor
                    hossz += len(sor) + 1
                for n, text in enumerate(mezok):
                    embed.add_field(name=f"Alattvalók ({len(subs)})" if n == 0 else "\u200b", value=text, inline=False)
            if not c.overlord_id and not subs:
                embed.description = "Független ország, nincsenek alattvalói."
            await interaction.response.send_message(embed=embed)

    @app_commands.command(name="befolyas", description="Alattvaló autonómiájának csökkentése és függőségének növelése")
    @app_commands.autocomplete(alattvalo=country_autocomplete)
    @app_commands.choices(mod=[
        app_commands.Choice(name="Gazdasági befektetés (−8 autonómia, +15 függőség)", value="befektetes"),
        app_commands.Choice(name="Közigazgatási szorosítás (−12 autonómia, +15 függőség)", value="szoritas"),
    ])
    async def befolyas(self, interaction: discord.Interaction, alattvalo: str, mod: app_commands.Choice[str]):
        from cogs.internal_affairs import get_or_create_political_profile
        async with get_session() as session:
            me = await self._mine(session, interaction.user.id)
            sub = await session.scalar(select(Country).where(Country.tag == alattvalo.upper()))
            if not me or not sub or sub.overlord_id != me.id or (sub.status or "active") == "dissolved":
                return await interaction.response.send_message("❌ Ez az ország nem a te alattvalód.", ephemeral=True)
            rnd = await _round(session)
            used_rows = (await session.scalars(
                select(RoundLog).where(
                    RoundLog.round_number == rnd,
                    RoundLog.event_type == CONTROL_EVENT,
                    RoundLog.country_id == sub.id,
                )
            )).all()
            if any(isinstance(r.data, dict) and r.data.get("overlord_id") == me.id for r in used_rows):
                return await interaction.response.send_message(
                    f"❌ Ebben a körben már alkalmaztál befolyásolást **{sub.name}** ellen.", ephemeral=True)

            old_aut = float(nz(sub.autonomy, 0.0))
            dep_bonus = 15.0
            if mod.value == "befektetes":
                cost = max(25_000_000.0, float(nz(sub.gdp, 0.0)) * 0.03)
                if float(nz(me.treasury, 0.0)) < cost:
                    return await interaction.response.send_message(
                        f"❌ Kevés a pénz: `{cost / 1e6:,.1f} M` kell, `{nz(me.treasury, 0.0) / 1e6:,.1f} M` van.",
                        ephemeral=True)
                me.treasury = float(nz(me.treasury, 0.0)) - cost
                sub.treasury = float(nz(sub.treasury, 0.0)) + cost * 0.80
                sub.autonomy = clamp(old_aut - 8.0, 0.0, 100.0)
                cost_text = f"`{cost / 1e6:,.1f} M` (80%-a {sub.name} kincstárába került)"
                label = "Gazdasági befektetés"
            else:
                pp_cost = 25.0
                cost = max(10_000_000.0, float(nz(sub.gdp, 0.0)) * 0.01)
                pol = await get_or_create_political_profile(session, me.id)
                if float(nz(pol.political_power, 0.0)) < pp_cost:
                    return await interaction.response.send_message(
                        f"❌ Kevés a politikai erő: `{pp_cost:.0f}` PP kell, `{nz(pol.political_power, 0.0):.0f}` PP van.",
                        ephemeral=True)
                if float(nz(me.treasury, 0.0)) < cost:
                    return await interaction.response.send_message(
                        f"❌ Kevés a pénz: `{cost / 1e6:,.1f} M` kell, `{nz(me.treasury, 0.0) / 1e6:,.1f} M` van.",
                        ephemeral=True)
                pol.political_power = float(nz(pol.political_power, 0.0)) - pp_cost
                me.treasury = float(nz(me.treasury, 0.0)) - cost
                sub.autonomy = clamp(old_aut - 12.0, 0.0, 100.0)
                if float(nz(sub.stability, 0.5)) > 0.15:
                    sub.stability = max(0.15, float(nz(sub.stability, 0.5)) - 0.02)
                cost_text = f"`{pp_cost:.0f}` PP és `{cost / 1e6:,.1f} M`"
                label = "Közigazgatási szorosítás"

            desc = (f"{me.name} {label.lower()}t hajtott végre {sub.name} területén: "
                    f"autonómia {old_aut:.0f} → {sub.autonomy:.0f}, +{dep_bonus:.0f} függőség {CONTROL_DURATION} körig.")
            session.add(RoundLog(
                round_number=rnd,
                country_id=sub.id,
                event_type=CONTROL_EVENT,
                description=desc,
                data={
                    "overlord_id": me.id,
                    "mode": mod.value,
                    "dep_bonus": dep_bonus,
                    "expires_round": rnd + CONTROL_DURATION,
                },
            ))
            await session.commit()
            new_bonus = await active_control_bonus(session, sub.id, me.id, rnd)
            new_dep = dependency_score(sub, me, new_bonus)
            await interaction.response.send_message(
                f"🔗 **{me.name}** — {label} (**{sub.name}**)\n"
                f"• Autonómia: `{old_aut:.0f}` → `{sub.autonomy:.0f}/100`\n"
                f"• Függőség: `{new_dep:.0f}/100` (`+{dep_bonus:.0f}` bónusz {CONTROL_DURATION} körig)\n"
                f"• Ár: {cost_text}"
            )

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

    @app_commands.command(name="annektal",
                          description=f"Saját bábállam bekebelezése (autonómia ≤ {ANNEX_MAX_AUTONOMY:.0f}, {ANNEX_PP_COST:.0f} PP)")
    @app_commands.autocomplete(alattvalo=country_autocomplete)
    async def annektal(self, interaction: discord.Interaction, alattvalo: str):
        async with get_session() as session:
            me = await self._mine(session, interaction.user.id)
            sub = await session.scalar(select(Country).where(Country.tag == alattvalo.upper()))
            err = await _annex_check(session, sub, me)
            if err:
                return await interaction.response.send_message(err, ephemeral=True)
            if sub.discord_user_id:
                return await interaction.response.send_message(
                    f"❌ **{sub.name}** országot játékos irányítja. Ha ő is beleegyezik, a GM a "
                    f"`/alattvalo beallit tipus:Bekebelezés az úrba` paranccsal végezheti el.", ephemeral=True)
            msg = (f"Biztosan bekebelezed **{sub.name}** ({sub.tag}) bábállamot? Az összes régiója, kincstára és "
                   f"hadereje hozzád kerül, az ország megszűnik. Ára `{ANNEX_PP_COST:.0f}` politikai erő és "
                   f"`{ANNEX_STABILITY_COST * 100:.0f}%` stabilitás. **Nem vonható vissza.**")
            view = AnnexConfirm(interaction.user.id, sub.id, me.id)
            await session.commit()
        await interaction.response.send_message(msg, view=view, ephemeral=True)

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
        app_commands.Choice(name="Bekebelezés az úrba (megszűnik)", value="annex"),
    ])
    @gm_only()
    async def beallit(self, interaction: discord.Interaction, alattvalo: str, tipus: app_commands.Choice[str],
                      ur: Optional[str] = None, autonomia: Optional[app_commands.Range[int, 0, 100]] = None,
                      ado_szazalek: Optional[app_commands.Range[int, 0, 50]] = None):
        async with get_session() as session:
            sub = await session.scalar(select(Country).where(Country.tag == alattvalo.upper()))
            if not sub:
                return await interaction.response.send_message("❌ Nincs ilyen ország.", ephemeral=True)
            if tipus.value == "annex":
                if not sub.overlord_id:
                    return await interaction.response.send_message("❌ Ennek az országnak nincs ura.", ephemeral=True)
                lord = await session.get(Country, sub.overlord_id)
                name, lord_name = sub.name, lord.name
                res = await annex_subject(session, sub, lord, await _round(session))
                await session.commit()
                return await interaction.response.send_message(
                    f"🏴 **[GM]** {lord_name} bekebelezte {name} országot "
                    f"({res['states']} régió, {res['units']} katonai egység).")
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
