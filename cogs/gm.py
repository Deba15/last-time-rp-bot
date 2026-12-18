import re
import discord
from discord.ext import commands
from discord import app_commands
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from database.engine import get_session
from database.models import Country, Modifier, RoundLog, GameState
from simulation.modifiers import ModifierType
from data.seed_data import CountryInitializer
from utils.permissions import gm_only
from cogs.help import build_gm_admin_help_embed
from cogs.country import country_autocomplete


def _slugify_channel_prefix(country: Country) -> str:
    """Discord-kompatibilis csatorna-előtagot készít az ország nevéből."""
    raw = (country.name or country.tag).strip().lower()
    slug = re.sub(r"[^0-9a-zA-ZáéíóöőúüűÁÉÍÓÖŐÚÜŰ-]+", "-", raw).strip("-")
    return slug or country.tag.lower()


async def _fetch_member_safe(guild: discord.Guild, user_id: int | None) -> discord.Member | None:
    if not guild or not user_id:
        return None
    member = guild.get_member(int(user_id))
    if member:
        return member
    try:
        return await guild.fetch_member(int(user_id))
    except (discord.NotFound, discord.HTTPException):
        return None


async def _setup_country_discord_assets(
    guild: discord.Guild,
    user: discord.Member,
    country: Country,
    prev_user_id: int | None = None,
) -> tuple[discord.Role, discord.CategoryChannel, list[discord.TextChannel]]:
    """Létrehozza (vagy újrahasznosítja) az ország rangját, kategóriáját és 3 szobáját."""
    # 1. Ország rangja
    role = discord.utils.find(lambda r: r.name.lower() == country.name.lower(), guild.roles)
    if not role:
        role = await guild.create_role(
            name=country.name,
            mentionable=True,
            reason=f"Ország kiosztása: {country.name} ({country.tag})",
        )

    # Korábbi vezető rangjának levétele, ha volt
    if prev_user_id and prev_user_id != user.id:
        prev_member = await _fetch_member_safe(guild, prev_user_id)
        if prev_member and role in prev_member.roles:
            await prev_member.remove_roles(role, reason=f"Ország átadva más játékosnak: {country.name}")

    # Új vezető rangjának kiosztása
    if role not in user.roles:
        await user.add_roles(role, reason=f"Ország kiosztva: {country.name} ({country.tag})")

    # 2. Ország kategória
    category = discord.utils.find(lambda c: c.name.lower() == country.name.lower(), guild.categories)
    if not category:
        category = await guild.create_category(
            name=country.name,
            reason=f"Ország szobái: {country.name} ({country.tag})",
        )

    default_role = guild.default_role
    gm_roles = [r for r in guild.roles if r.name.lower() in ("gm", "game master", "admin")]
    prefix = _slugify_channel_prefix(country)

    # 1. Diplomácia: mindenki látja és írhat bele
    diplomacia_overwrites = {
        default_role: discord.PermissionOverwrite(read_messages=True, send_messages=True),
        role: discord.PermissionOverwrite(read_messages=True, send_messages=True),
    }

    # 2. Belügyek és infók: mindenki látja, de CSAK az ország vezetője (és GM/bot) írhat bele
    belugyek_overwrites = {
        default_role: discord.PermissionOverwrite(read_messages=True, send_messages=False),
        role: discord.PermissionOverwrite(read_messages=True, send_messages=True),
    }
    if guild.me:
        belugyek_overwrites[guild.me] = discord.PermissionOverwrite(read_messages=True, send_messages=True)
    for gr in gm_roles:
        belugyek_overwrites[gr] = discord.PermissionOverwrite(read_messages=True, send_messages=True)

    # 3. Parancsok és kémkedés: csak az ország vezetője, a GM-ek és a bot látják és írhatnak bele
    parancsok_overwrites = {
        default_role: discord.PermissionOverwrite(read_messages=False),
        role: discord.PermissionOverwrite(read_messages=True, send_messages=True),
    }
    if guild.me:
        parancsok_overwrites[guild.me] = discord.PermissionOverwrite(read_messages=True, send_messages=True)
    for gr in gm_roles:
        parancsok_overwrites[gr] = discord.PermissionOverwrite(read_messages=True, send_messages=True)

    channel_specs = [
        (f"{prefix}-diplomácia", diplomacia_overwrites, False),
        (f"{prefix}-belügyek-és-infok", belugyek_overwrites, False),
        (f"{prefix}-parancsok-és-kémkedés", parancsok_overwrites, True),
    ]

    created_or_existing: list[discord.TextChannel] = []
    for ch_name, overwrites, send_welcome in channel_specs:
        existing_ch = discord.utils.get(category.text_channels, name=ch_name)
        if existing_ch:
            await existing_ch.edit(overwrites=overwrites, reason=f"Jogosultságok frissítve: {country.name}")
            created_or_existing.append(existing_ch)
        else:
            new_ch = await guild.create_text_channel(
                ch_name,
                category=category,
                overwrites=overwrites,
                reason=f"Ország szoba létrehozása: {country.name} ({country.tag})",
            )
            created_or_existing.append(new_ch)
            if send_welcome:
                try:
                    await new_ch.send(
                        f"🏛️ Üdvözlünk **{country.name} (`{country.tag}`)** élén, {user.mention}!\n"
                        f"Ez a privát szobád, ide csak te és a GM-ek látnak be. "
                        f"Kezdéshez használd az `/attekintes` parancsot!"
                    )
                except discord.HTTPException:
                    pass

    return role, category, created_or_existing


class GMCog(commands.GroupCog, group_name="rp-gm"):
    """Cog for Game Master commands."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="sugo", description="GM & admin kézikönyv megjelenítése")
    @gm_only()
    async def gm_help(self, interaction: discord.Interaction):
        """Show the structured GM & Admin handbook."""
        embed = build_gm_admin_help_embed(self.bot)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="assign", description="Ország kiosztása játékosnak (ranggal és szobákkal együtt)")
    @app_commands.autocomplete(country_tag=country_autocomplete)
    @app_commands.describe(
        user="A játékos, aki megkapja az országot",
        country_tag="Az ország kódja (pl. HUN, GER)",
    )
    @gm_only()
    async def assign(self, interaction: discord.Interaction, user: discord.Member, country_tag: str):
        """Assigns a country to a Discord user, grants its role, and creates its category & channels."""
        await interaction.response.defer()
        async with get_session() as session:
            country = await session.scalar(
                select(Country).options(selectinload(Country.states)).where(Country.tag == country_tag.upper())
            )
            if not country:
                return await interaction.followup.send("❌ Az ország nem található.", ephemeral=True)

            prev_user_id = country.discord_user_id
            country.discord_user_id = user.id
            initializer = CountryInitializer()
            await initializer.initialize_country(country, session)
            await session.commit()

            country_name = country.name
            country_tag_val = country.tag

        discord_status = ""
        if interaction.guild:
            try:
                role, category, channels = await _setup_country_discord_assets(
                    interaction.guild, user, country, prev_user_id=prev_user_id
                )
                ch_mentions = "\n".join(f"• {ch.mention}" for ch in channels)
                discord_status = (
                    f"\n\n🎭 **Kiosztott rang:** {role.mention}\n"
                    f"📁 **Kategória:** `{category.name}`\n"
                    f"💬 **Szobák:**\n{ch_mentions}"
                )
            except discord.Forbidden:
                discord_status = (
                    "\n\n⚠️ **Figyelem:** Az adatbázisban kiosztottam az országot, de a botnak nincs elég jogosultsága "
                    "(**Rangok kezelése** / **Csatornák kezelése**), vagy a bot rangja az ország rangja alatt van."
                )
            except Exception as exc:
                discord_status = f"\n\n⚠️ **Figyelem:** Az ország kiosztva, de a szobák/rang létrehozása hibára futott: `{exc}`"

        embed = discord.Embed(
            title="🏳️ Ország kiosztva",
            description=f"{user.mention} mostantól **{country_name} (`{country_tag_val}`)** vezetője!{discord_status}",
            color=discord.Color.green(),
        )
        await interaction.followup.send(embed=embed)

    @app_commands.command(name="unassign", description="Játékos leválasztása az országról (és rang levétele)")
    @app_commands.autocomplete(country_tag=country_autocomplete)
    @app_commands.describe(
        country_tag="Az ország kódja",
        szobak_torlese="Ha True, törli az ország kategóriáját, szobáit és rangját is (alapértelmezett: False)",
    )
    @gm_only()
    async def unassign(self, interaction: discord.Interaction, country_tag: str, szobak_torlese: bool = False):
        """Removes the current player from a country and removes their country role."""
        await interaction.response.defer()
        async with get_session() as session:
            country = await session.scalar(select(Country).where(Country.tag == country_tag.upper()))
            if not country:
                return await interaction.followup.send("❌ Az ország nem található.", ephemeral=True)

            prev_user_id = country.discord_user_id
            country_name = country.name
            country.discord_user_id = None
            await session.commit()

        extra_notes = []
        if interaction.guild:
            try:
                role = discord.utils.find(lambda r: r.name.lower() == country_name.lower(), interaction.guild.roles)
                if role and prev_user_id:
                    member = await _fetch_member_safe(interaction.guild, prev_user_id)
                    if member and role in member.roles:
                        await member.remove_roles(role, reason=f"Ország elvéve: {country_name}")
                        extra_notes.append(f"🎭 **{role.name}** rang levéve a játékosról.")

                if szobak_torlese:
                    category = discord.utils.find(
                        lambda c: c.name.lower() == country_name.lower(), interaction.guild.categories
                    )
                    if category:
                        for ch in list(category.channels):
                            await ch.delete(reason=f"Ország törlése: {country_name}")
                        await category.delete(reason=f"Ország törlése: {country_name}")
                        extra_notes.append(f"🗑️ `{country_name}` kategória és szobái törölve.")
                    if role:
                        await role.delete(reason=f"Ország törlése: {country_name}")
                        extra_notes.append(f"🗑️ `{role.name}` rang törölve.")
            except Exception as exc:
                extra_notes.append(f"⚠️ Discord takarítási hiba: `{exc}`")

        suffix = ("\n" + "\n".join(extra_notes)) if extra_notes else ""
        await interaction.followup.send(f"✅ Játékos leválasztva **{country_name}** éléről.{suffix}")

    modifier_group = app_commands.Group(name="modifier", description="GM: országmódosítók kezelése")

    @modifier_group.command(name="add", description="GM: módosító felvétele egy országra")
    @app_commands.autocomplete(country_tag=country_autocomplete)
    @app_commands.choices(modifier_type=[
        app_commands.Choice(name=t.name, value=t.name) for t in ModifierType
    ])
    @gm_only()
    async def modifier_add(self, interaction: discord.Interaction, country_tag: str, modifier_type: str, value: float, name: str, description: str, duration_rounds: int = None, target_sector: str = None):
        """Add a modifier to a country."""
        async with get_session() as session:
            country = await session.scalar(select(Country).where(Country.tag == country_tag.upper()))
            if not country:
                return await interaction.response.send_message("❌ Nincs ilyen ország.", ephemeral=True)

            game_state = await session.scalar(select(GameState).limit(1))
            current_round = game_state.current_round if game_state else 0
            expires_round = (current_round + duration_rounds) if duration_rounds is not None else None

            mod = Modifier(
                country_id=country.id,
                modifier_type=ModifierType[modifier_type].value,
                value=value,
                name=name,
                description=description,
                applied_round=current_round,
                expires_round=expires_round,
                target_sector=target_sector,
                is_active=True
            )
            session.add(mod)
            await session.commit()
            await interaction.response.send_message(f"✅ **{country.name}** új módosítót kapott: **{name}**" + (f" ({duration_rounds} körig)." if duration_rounds else "."))

    @modifier_group.command(name="remove", description="GM: módosító kikapcsolása")
    @app_commands.autocomplete(country_tag=country_autocomplete)
    @gm_only()
    async def modifier_remove(self, interaction: discord.Interaction, country_tag: str, modifier_id: int):
        """Deactivate a modifier."""
        async with get_session() as session:
            mod = await session.scalar(select(Modifier).where(Modifier.id == modifier_id))
            if not mod:
                return await interaction.response.send_message("❌ Nincs ilyen módosító.", ephemeral=True)

            mod.is_active = False
            await session.commit()
            await interaction.response.send_message("✅ A módosító kikapcsolva.")

    @modifier_group.command(name="list", description="GM: egy ország érvényes módosítói")
    @app_commands.autocomplete(country_tag=country_autocomplete)
    @gm_only()
    async def modifier_list(self, interaction: discord.Interaction, country_tag: str):
        """List active modifiers for a country."""
        async with get_session() as session:
            country = await session.scalar(select(Country).where(Country.tag == country_tag.upper()))
            if not country:
                return await interaction.response.send_message("❌ Nincs ilyen ország.", ephemeral=True)

            mods = await session.scalars(select(Modifier).where(Modifier.country_id == country.id, Modifier.is_active == True))
            mod_list = "\n".join([f"`{m.id}` {m.name} ({m.value:+.3f})" for m in mods]) or "Nincs érvényes módosító."
            await interaction.response.send_message(f"**{country.name} módosítói:**\n{mod_list}")

    @app_commands.command(name="set", description="GM: egy országadat közvetlen átírása")
    @app_commands.autocomplete(country_tag=country_autocomplete)
    @gm_only()
    async def set_field(self, interaction: discord.Interaction, country_tag: str, field: str, value: str):
        """Directly set a country field."""
        allowed_fields = ['tax_rate', 'stability', 'corruption', 'technology_level', 'infrastructure_level', 'literacy_rate', 'government_type', 'economic_system', 'gdp', 'treasury', 'national_debt', 'currency_name', 'currency_symbol']
        if field not in allowed_fields:
            return await interaction.response.send_message(f"❌ Ezt a mezőt nem lehet átírni. Lehetséges: {', '.join(allowed_fields)}", ephemeral=True)

        async with get_session() as session:
            country = await session.scalar(select(Country).where(Country.tag == country_tag.upper()))
            if not country:
                return await interaction.response.send_message("❌ Nincs ilyen ország.", ephemeral=True)

            try:
                current_val = getattr(country, field)
                if isinstance(current_val, float):
                    setattr(country, field, float(value))
                elif isinstance(current_val, int):
                    setattr(country, field, int(value))
                else:
                    setattr(country, field, str(value))
                if field == 'government_type':
                    country.ideology = None  # a térkép panelje innentől az új rendszert mutatja

                await session.commit()
                await interaction.response.send_message(f"✅ **{country.name}**: `{field}` = `{value}`.")
            except ValueError:
                await interaction.response.send_message("❌ Ez az érték nem illik ehhez a mezőhöz (szám kell?).", ephemeral=True)

    async def _tomb_autocomplete(self, interaction: discord.Interaction, current: str):
        from simulation.kina_klikkek import KLIKK_1921
        nevek = {t for t, _ in KLIKK_1921.values() if t}
        async with get_session() as session:
            nevek |= {n for n in (await session.scalars(select(Country.klikk_tomb))).all() if n}
        cur = (current or "").lower()
        talalat = sorted(n for n in nevek if cur in n.lower())
        valasz = [app_commands.Choice(name=n, value=n) for n in talalat[:24]]
        if current and current not in nevek:
            valasz.insert(0, app_commands.Choice(name=f"Új tömb: {current}"[:100], value=current[:100]))
        return valasz[:25]

    @app_commands.command(name="klikk", description="GM: kínai hadúr szövetségi tömbje és szerepe (a térkép Klikkek nézete)")
    @app_commands.describe(
        country_tag="Az ország (pl. SHN)",
        szerep="Vezető, lojalista, szövetséges, semleges; vagy 1921-es alap / törlés",
        tomb="A tömb neve (pl. Csili klikk); semleges szerepnél és törlésnél hagyd üresen",
    )
    @app_commands.choices(szerep=[
        app_commands.Choice(name="Vezető", value="vezeto"),
        app_commands.Choice(name="Lojalista", value="lojalista"),
        app_commands.Choice(name="Szövetséges", value="szovetseges"),
        app_commands.Choice(name="Semleges hadúr", value="semleges"),
        app_commands.Choice(name="Vissza az 1921-es alapra", value="alap"),
        app_commands.Choice(name="Nem tartozik egyik klikkhez sem (törlés)", value="torles"),
    ])
    @app_commands.autocomplete(country_tag=country_autocomplete, tomb=_tomb_autocomplete)
    @gm_only()
    async def klikk(self, interaction: discord.Interaction, country_tag: str, szerep: app_commands.Choice[str],
                    tomb: str | None = None):
        from simulation.kina_klikkek import klikk_felirat, klikk_info
        async with get_session() as session:
            country = await session.scalar(select(Country).where(Country.tag == country_tag.upper()))
            if not country:
                return await interaction.response.send_message("❌ Nincs ilyen ország.", ephemeral=True)
            if szerep.value == "alap":
                country.klikk_tomb, country.klikk_szerep = None, None
            elif szerep.value == "torles":
                country.klikk_tomb, country.klikk_szerep = "", ""
            elif szerep.value == "semleges":
                country.klikk_tomb, country.klikk_szerep = "", "semleges"
            else:
                if not tomb or not tomb.strip():
                    return await interaction.response.send_message(
                        "❌ Ehhez a szerephez add meg a tömb nevét (pl. Csili klikk).", ephemeral=True)
                country.klikk_tomb, country.klikk_szerep = tomb.strip()[:80], szerep.value
            felirat = klikk_felirat(klikk_info(country)) or "nem tartozik klikkhez"
            await session.commit()
            await interaction.response.send_message(f"✅ **{country.name}**: {felirat}. A térkép Klikkek nézete frissül.")

    @app_commands.command(name="event", description="GM: esemény bejegyzése az ország naplójába")
    @app_commands.autocomplete(country_tag=country_autocomplete)
    @gm_only()
    async def event(self, interaction: discord.Interaction, country_tag: str, description: str):
        """Log a narrative event."""
        async with get_session() as session:
            country = await session.scalar(select(Country).where(Country.tag == country_tag.upper()))
            if not country:
                return await interaction.response.send_message("❌ Nincs ilyen ország.", ephemeral=True)

            game_state = await session.scalar(select(GameState).limit(1))
            current_round = game_state.current_round if game_state else 0

            log = RoundLog(
                round_number=current_round,
                country_id=country.id,
                event_type="gm_event",
                description=description,
            )
            session.add(log)
            await session.commit()
            await interaction.response.send_message(f"📜 **{country.name}** naplójába bekerült: {description}")

    @app_commands.command(name="tax", description="GM: adókulcs beállítása (0.0 és 1.0 között)")
    @app_commands.autocomplete(country_tag=country_autocomplete)
    @gm_only()
    async def tax(self, interaction: discord.Interaction, country_tag: str, rate: float):
        """Set tax rate."""
        if not (0.0 <= rate <= 1.0):
            return await interaction.response.send_message("❌ Az adókulcs 0.0 és 1.0 között lehet.", ephemeral=True)

        async with get_session() as session:
            country = await session.scalar(select(Country).where(Country.tag == country_tag.upper()))
            if not country:
                return await interaction.response.send_message("❌ Nincs ilyen ország.", ephemeral=True)

            country.tax_rate = rate
            await session.commit()
            await interaction.response.send_message(f"✅ **{country.name}** adókulcsa mostantól {rate*100:.0f}%.")

    @app_commands.command(name="budget", description="GM: költségvetési arány a GDP-hez (0.0 és 0.25 között)")
    @app_commands.autocomplete(country_tag=country_autocomplete)
    @app_commands.choices(category=[
        app_commands.Choice(name="Hadügy", value="military_budget_ratio"),
        app_commands.Choice(name="Jólét, közigazgatás", value="civil_budget_ratio"),
        app_commands.Choice(name="Kutatás", value="research_budget_ratio"),
        app_commands.Choice(name="Infrastruktúra", value="infrastructure_budget_ratio"),
        app_commands.Choice(name="Oktatás", value="education_budget_ratio"),
        app_commands.Choice(name="Egészségügy", value="healthcare_budget_ratio"),
    ])
    @gm_only()
    async def set_budget(self, interaction: discord.Interaction, country_tag: str, category: str, ratio: float):
        """Set a country's GDP-proportional budget ratio (0.0 - 0.25)."""
        if not (0.0 <= ratio <= 0.25):
            return await interaction.response.send_message("A rátának 0.0 és 0.25 között kell lennie.", ephemeral=True)

        async with get_session() as session:
            country = await session.scalar(select(Country).where(Country.tag == country_tag.upper()))
            if not country:
                return await interaction.response.send_message("❌ Nincs ilyen ország.", ephemeral=True)

            setattr(country, category, ratio)
            from simulation.economy import get_or_create_economic_policy
            policy = await get_or_create_economic_policy(session, country.id)
            policy_map = {
                "military_budget_ratio": "military_ratio",
                "civil_budget_ratio": "welfare_ratio",
                "research_budget_ratio": "research_ratio",
                "infrastructure_budget_ratio": "infrastructure_ratio",
                "education_budget_ratio": "education_ratio",
                "healthcare_budget_ratio": "healthcare_ratio",
            }
            if category in policy_map:
                setattr(policy, policy_map[category], ratio)
            await session.commit()
            await interaction.response.send_message(
                f"✅ **{country.name}** `{category}` rátája beállítva: **{ratio*100:.1f}%** GDP."
            )


async def setup(bot: commands.Bot):
    await bot.add_cog(GMCog(bot))
