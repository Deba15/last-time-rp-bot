from simulation.utils import nz
import random
import discord
from discord.ext import commands
from discord import app_commands
from sqlalchemy import select

from database.engine import get_session
from database.models import Country, GameState, Modifier
from cogs.country import country_autocomplete
from simulation.utils import clamp
from utils.formatters import format_currency
from utils.audit import send_audit_log



def _modosito_nevek(nevek):
    """Ismétlés és belső előtag nélkül; a régi 'TECH_PACT (ENG)' alakot is olvashatóvá teszi."""
    import re
    from cogs.diplomacy import TREATY_CONFIG
    ki = []
    for n in nevek:
        n = re.sub(r"^\[[A-Z_]+\]\s*", "", n or "")
        m = re.fullmatch(r"([A-Z_]+) \((\w+)\)", n)
        if m and m.group(1).lower() in TREATY_CONFIG:
            n = f"{TREATY_CONFIG[m.group(1).lower()]['label'].split(' (')[0]}: {m.group(2)}"
        if n and n not in ki:
            ki.append(n)
    return ki


async def _hadsereg_jelentes(session, target: Country, fuzz) -> list[tuple[str, str]]:
    """A célország haderejének becslése embed-mezőkként: (cím, szöveg)."""
    from cogs.military import DOCTRINE_LABELS, calculate_military_summary
    from simulation.hadseregcsoport import _keszlet
    db = lambda n: f"{max(1, round(fuzz(n))):,}" if n else "0"
    o = await calculate_military_summary(session, target)
    p = o["profile"]
    osszes = (f"Aktív: `~{db(o['active_total'])}` | Tartalék: `~{db(o['reserve_total'])}` | Kiképzés alatt: `~{db(o['training_total'])}`\n"
              f"Harcérték: szárazföld `~{fuzz(o['land_power']):,.0f}`, légierő `~{fuzz(o['air_power']):,.0f}`, "
              f"flotta `~{fuzz(o['naval_power']):,.0f}`\n"
              f"Doktrína: {DOCTRINE_LABELS.get(p.doctrine, p.doctrine or '?').split(' (')[0]} | Erődítés: `{p.fortification_level or 0}/10`")
    keszlet = [k for k in (await _keszlet(session, target.id)).values() if k["aktiv"] or k["tartalek"]]
    keszlet.sort(key=lambda k: -(k["aktiv"] + k["tartalek"]))
    sorok, hossz = [], 0
    for n, k in enumerate(keszlet):
        sor = f"• {k['nev']}: `~{db(k['aktiv'])}`" + (f" (+`~{db(k['tartalek'])}` tartalék)" if k["tartalek"] else "")
        if hossz + len(sor) > 980:
            sorok.append(f"… és még {len(keszlet) - n} fajta")
            break
        sorok.append(sor)
        hossz += len(sor) + 1
    return [("🪖 Becsült haderő", osszes), ("Alakulatok", "\n".join(sorok) or "Nincs bevethető alakulata.")]


class EspionageCog(commands.GroupCog, group_name="hirszerzes"):
    """Quality-based intelligence and counter-intelligence commands."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @staticmethod
    def _upgrade_cost(current_level: int, levels: int) -> float:
        return float(sum(int(1_000_000 * (1.06 ** lvl)) for lvl in range(current_level, current_level + levels)))

    @app_commands.command(name="status", description="Hírszerzési és elhárítási szinted, és hogy kit mikor figyelhetsz meg újra")
    async def status(self, interaction: discord.Interaction):
        """Show own intel and counter-intel levels and active spy cooldowns."""
        await interaction.response.defer(ephemeral=True)
        async with get_session() as session:
            country = await session.scalar(select(Country).where(Country.discord_user_id == interaction.user.id))
            if not country:
                return await interaction.followup.send("Nincs hozzád rendelt ország.", ephemeral=True)

            game_state = await session.scalar(select(GameState).limit(1))
            current_round = game_state.current_round if game_state else 0
            cooldowns = country.spy_cooldowns if isinstance(country.spy_cooldowns, dict) else {}
            active_cds = {tag: rnd for tag, rnd in cooldowns.items() if isinstance(rnd, int) and rnd > current_round}

            embed = discord.Embed(title=f"🕵️ Hírszerzési állapot: {country.name}", color=discord.Color.dark_purple())
            embed.add_field(name="Hírszerzés", value=f"{country.intel_level or 1} / 100", inline=True)
            embed.add_field(name="Elhárítás", value=f"{country.counter_intel_level or 1} / 100", inline=True)
            cd_text = "\n".join(f"• **{tag}**: Kör #{rnd}-ig" for tag, rnd in active_cds.items()) or "Bármelyik ország ellen indíthatsz műveletet."
            embed.add_field(name="Várakozás célpontonként", value=cd_text, inline=False)
            await interaction.followup.send(embed=embed, ephemeral=True)

    @app_commands.command(name="upgrade", description="Hírszerzés vagy elhárítás fejlesztése a kincstárból (max 100)")
    @app_commands.choices(branch=[
        app_commands.Choice(name="Hírszerzés (intel)", value="intel"),
        app_commands.Choice(name="Elhárítás (counter_intel)", value="counter_intel"),
    ])
    async def upgrade(self, interaction: discord.Interaction, branch: str, levels: int = 1):
        """Upgrade intel or counter_intel level exponentially."""
        if levels < 1:
            return await interaction.response.send_message("Legalább 1 szintet kell fejleszteni.", ephemeral=True)

        await interaction.response.defer()
        async with get_session() as session:
            country = await session.scalar(select(Country).where(Country.discord_user_id == interaction.user.id))
            if not country:
                return await interaction.followup.send("Nincs hozzád rendelt ország.", ephemeral=True)

            current_lvl = (country.intel_level or 1) if branch == "intel" else (country.counter_intel_level or 1)
            if current_lvl + levels > 100:
                return await interaction.followup.send(
                    f"Maximum 100-as szint érhető el! Jelenlegi szint: {current_lvl}/100.",
                    ephemeral=True,
                )

            cost = self._upgrade_cost(current_lvl, levels)
            if (country.treasury or 0.0) < cost:
                return await interaction.followup.send(
                    f"Nincs elég pénz a kincstárban! Szükséges: {format_currency(cost, country.currency_symbol)} | "
                    f"Elérhető: {format_currency(country.treasury or 0.0, country.currency_symbol)}",
                    ephemeral=True,
                )

            country.treasury = (country.treasury or 0.0) - cost
            new_lvl = current_lvl + levels
            if branch == "intel":
                country.intel_level = new_lvl
                branch_label = "Hírszerzés"
            else:
                country.counter_intel_level = new_lvl
                branch_label = "Elhárítás"

            await session.commit()

        await send_audit_log(
            self.bot,
            f"🕵️ Hírszerzés fejlesztés: {country.tag}",
            f"Ágazat: {branch_label}\nSzint: {current_lvl} → {new_lvl}\nKöltség: {format_currency(cost, country.currency_symbol)}",
            discord.Color.dark_purple(),
        )
        await interaction.followup.send(
            f"✅ **{country.name}** — {branch_label} fejlesztve: **{current_lvl} → {new_lvl}/100** "
            f"(Költség: {format_currency(cost, country.currency_symbol)})."
        )

    @app_commands.command(name="spy", description="Hírszerzési művelet indítása egy célország ellen")
    @app_commands.autocomplete(country_tag=country_autocomplete)
    async def spy(self, interaction: discord.Interaction, country_tag: str):
        """Run a spy operation against a target country."""
        await interaction.response.defer(ephemeral=True)
        async with get_session() as session:
            attacker = await session.scalar(select(Country).where(Country.discord_user_id == interaction.user.id))
            if not attacker:
                return await interaction.followup.send("Nincs hozzád rendelt ország.", ephemeral=True)

            target = await session.scalar(select(Country).where(Country.tag == country_tag.upper()))
            if not target:
                return await interaction.followup.send("A célország nem található.", ephemeral=True)

            if attacker.id == target.id:
                return await interaction.followup.send("Saját országod ellen nem kémkedhetsz.", ephemeral=True)

            game_state = await session.scalar(select(GameState).limit(1))
            current_round = game_state.current_round if game_state else 0

            cooldowns = dict(attacker.spy_cooldowns) if isinstance(attacker.spy_cooldowns, dict) else {}
            cd_until = cooldowns.get(target.tag)
            if isinstance(cd_until, int) and cd_until > current_round:
                return await interaction.followup.send(
                    f"**{target.name} ({target.tag})** ellen még nem indíthatsz újabb műveletet. Legközelebb a #{cd_until}. körben.",
                    ephemeral=True,
                )

            op_cost = max(500_000.0, (attacker.gdp or 0.0) * 0.005)
            if (attacker.treasury or 0.0) < op_cost:
                return await interaction.followup.send(
                    f"Nincs elég pénz a művelethez! Szükséges: {format_currency(op_cost, attacker.currency_symbol)}",
                    ephemeral=True,
                )

            attacker.treasury = (attacker.treasury or 0.0) - op_cost
            cooldowns[target.tag] = current_round + 3
            attacker.spy_cooldowns = cooldowns

            from cogs.research import get_research_bonuses
            att_res = await get_research_bonuses(session, attacker.id)
            tgt_res = await get_research_bonuses(session, target.id)
            att_cipher = float(att_res.get("cipher_bonus", 0))
            tgt_cipher = float(tgt_res.get("cipher_bonus", 0))

            att_intel = (attacker.intel_level or 1) + (att_cipher * 0.5)
            tgt_cintel = (target.counter_intel_level or 1) + tgt_cipher
            att_tech = attacker.technology_level or 3.0
            tgt_tech = target.technology_level or 3.0
            success_chance = clamp(
                0.45 + (att_intel - tgt_cintel) * 0.008 + (att_tech - tgt_tech) * 0.03,
                0.10,
                0.90,
            )

            succeeded = random.random() <= success_chance

            if succeeded:
                active_mods = (await session.execute(
                    select(Modifier.name).where(Modifier.country_id == target.id, Modifier.is_active == True)
                )).scalars().all()
                fuzz = lambda v: v * random.uniform(0.92, 1.08)
                hadsereg = await _hadsereg_jelentes(session, target, fuzz)
                await session.commit()

                est_gdp = fuzz(target.gdp or 0.0)
                est_treasury = fuzz(target.treasury or 0.0)
                est_stab = clamp(fuzz(nz(target.stability, 0.5)), 0.0, 1.0)
                est_tech = clamp(fuzz(target.technology_level or 3.0), 0.0, 10.0)

                embed = discord.Embed(
                    title=f"🕵️ Hírszerzési jelentés: {target.name} ({target.tag})",
                    description=f"Becsült adatok (±8% hibahatár) | Sikerességi esély: {success_chance*100:.0f}%",
                    color=discord.Color.dark_green(),
                )
                embed.add_field(name="Becsült GDP", value=format_currency(est_gdp, target.currency_symbol), inline=True)
                embed.add_field(name="Becsült kassza", value=format_currency(est_treasury, target.currency_symbol), inline=True)
                embed.add_field(name="Becsült stabilitás", value=f"{est_stab*100:.0f}%", inline=True)
                embed.add_field(name="Becsült technológia", value=f"{est_tech:.1f}/10", inline=True)
                for cim, szoveg in hadsereg:
                    embed.add_field(name=cim, value=szoveg, inline=False)
                mod_names = ", ".join(_modosito_nevek(active_mods)) or "Nem észleltünk aktív módosítót."
                embed.add_field(name="Észlelt módosítók", value=mod_names[:1024], inline=False)

                await send_audit_log(
                    self.bot,
                    f"🕵️ Sikeres kémkedés: {attacker.tag} → {target.tag}",
                    f"Ügynökség: {attacker.name} ({interaction.user.mention})\nEsély: {success_chance*100:.0f}%",
                    discord.Color.dark_purple(),
                )
                return await interaction.followup.send(embed=embed, ephemeral=True)

            # Caught!
            attacker.stability = clamp((nz(attacker.stability, 0.5)) - 0.03, 0.0, 1.0)
            await session.commit()

        await send_audit_log(
            self.bot,
            f"🚨 Lebukott kémkedés: {attacker.tag} → {target.tag}",
            f"Elkövető: {attacker.name} ({interaction.user.mention})\nBüntetés: -3% stabilitás",
            discord.Color.red(),
        )
        await interaction.followup.send(
            f"❌ A művelet lebukott **{target.name}** elhárításán! Stabilitásod **-3%**-kal csökkent.",
            ephemeral=True,
        )
        if interaction.channel:
            try:
                await interaction.channel.send(
                    f"🚨 **Diplomáciai incidens!** **{target.name} ({target.tag})** elhárítása leleplezett egy "
                    f"**{attacker.name} ({attacker.tag})** által indított hírszerzési műveletet!"
                )
            except discord.HTTPException:
                pass


async def setup(bot: commands.Bot):
    await bot.add_cog(EspionageCog(bot))
