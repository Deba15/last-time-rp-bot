import re
import discord
from discord.ext import commands
from discord import app_commands
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from database.engine import get_session
from database.models import BekesMegszallas, Country, Modifier, RoundLog, GameState, State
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


async def _regio_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    """Régiókereső. A kivonulásnál csak a most megszállt régiókat adja."""
    async with get_session() as session:
        q = (select(State.id, State.name, Country.tag).join(Country, Country.id == State.country_id)
             .where(State.name.ilike(f"%{current}%")).order_by(State.name).limit(25))
        if interaction.command and interaction.command.name == "kivonulas":
            from simulation.megszallas import ervenyes_megszallasok
            q = q.where(State.id.in_([m.state_id for m in await ervenyes_megszallasok(session)]))
        return [app_commands.Choice(name=f"{n} ({t})"[:100], value=str(i)) for i, n, t in (await session.execute(q)).all()]


async def _regio(session, ertek: str) -> State | None:
    """A listából választott régió (azonosító), vagy kézzel beírt pontos név."""
    if ertek.strip().isdigit():
        return await session.get(State, int(ertek))
    return (await session.scalars(select(State).where(State.name == ertek.strip()))).first()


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

    @app_commands.command(name="megszallas", description="GM: régió megszállása háború nélkül (a tulajdonosé marad), vagy a feltételek módosítása")
    @app_commands.describe(
        regio="Melyik régiót szállják meg", megszallo="Melyik ország csapatai",
        ado_szazalek="A régió adójának hány százaléka megy a megszállóhoz (alap: 50)",
        nyersanyag_szazalek="A régió nyersanyagának hány százaléka (alap: 100)",
        ellenallas="Sztrájk, szabotázs 0–100: ennyi százalékkal kap kevesebbet a megszálló, és drágább neki (alap: 0)",
        koltseg_millio="A csapatok évi költsége millióban (üresen: a régió GDP-jének 2%-a)")
    @app_commands.autocomplete(regio=_regio_autocomplete, megszallo=country_autocomplete)
    @gm_only()
    async def megszallas(self, interaction: discord.Interaction, regio: str, megszallo: str,
                         ado_szazalek: app_commands.Range[int, 0, 100] | None = None,
                         nyersanyag_szazalek: app_commands.Range[int, 0, 100] | None = None,
                         ellenallas: app_commands.Range[int, 0, 100] | None = None,
                         koltseg_millio: app_commands.Range[float, 0, 100000] | None = None):
        from simulation.megszallas import NYERSANYAGOK, elszamolas, nyersanyag_mozgas, regio_megszallasa
        from utils.audit import send_audit_log
        from utils.cimkek import NYERSANYAG
        from utils.formatters import format_currency
        await interaction.response.defer()
        async with get_session() as session:
            st = await _regio(session, regio)
            if not st or not st.country_id:
                return await interaction.followup.send("❌ Nincs ilyen régió, vagy nincs gazdája. Válassz a listából.")
            occ = await session.scalar(select(Country).where(Country.tag == megszallo.upper()))
            if not occ:
                return await interaction.followup.send("❌ Nincs ilyen ország.")
            if occ.id == st.country_id:
                return await interaction.followup.send("❌ Ez a régió már a megszállóé, a sajátját nem szállhatja meg.")
            owner = await session.get(Country, st.country_id)
            gs = await session.scalar(select(GameState).limit(1))
            kor = gs.current_round if gs else 0
            m = await regio_megszallasa(session, st.id)
            if m and m.occupier_id != occ.id:
                m.vege_kor = kor    # másik ország veszi át
                m = None
            uj = m is None
            if uj:
                m = BekesMegszallas(state_id=st.id, owner_id=owner.id, occupier_id=occ.id, kezdet_kor=kor,
                                    ado_arany=0.5, nyersanyag_arany=1.0, ellenallas=0.0)
                session.add(m)
            if ado_szazalek is not None:
                m.ado_arany = ado_szazalek / 100
            if nyersanyag_szazalek is not None:
                m.nyersanyag_arany = nyersanyag_szazalek / 100
            if ellenallas is not None:
                m.ellenallas = ellenallas / 100
            if koltseg_millio is not None:
                m.koltseg = koltseg_millio * 1_000_000
            await session.flush()
            if uj:
                for c, szoveg in ((owner, f"{occ.name} csapatai megszállták: {st.name}. A terület továbbra is {owner.name} része."),
                                  (occ, f"Csapataink megszállták: {st.name} ({owner.name}).")):
                    session.add(RoundLog(round_number=kor, country_id=c.id, event_type="OCCUPATION", description=szoveg))
            e = await elszamolas(session, m, float(gs.game_years_per_round or 1.0) if gs else 1.0)
            mozgas = await nyersanyag_mozgas(session, occ.id)
            await session.commit()

            nyers = ", ".join(f"{NYERSANYAG[r]} {mozgas[r]:+.0f}" for r in NYERSANYAGOK if abs(mozgas[r]) >= 0.5) or "nincs"
            embed = discord.Embed(
                title=f"🪖 {st.name}: " + ("megszállás" if uj else "a megszállás feltételei módosultak"),
                description=f"**{occ.name}** csapatai állnak a régióban. A terület továbbra is **{owner.name}** része.",
                color=discord.Color.dark_red())
            embed.add_field(name=f"{owner.name} veszít", value=f"kb. {format_currency(e['elvont'], owner.currency_symbol)} adót körönként")
            embed.add_field(name=f"{occ.name} kap", value=(
                f"kb. {format_currency(e['kapott'], occ.currency_symbol)} adót\n"
                f"mínusz {format_currency(e['koltseg'], occ.currency_symbol)} a csapatokra\n"
                f"**{format_currency(e['netto'], occ.currency_symbol)}** körönként"))
            embed.add_field(name=f"{occ.name} nyersanyaga a megszállásokból", value=nyers, inline=False)
            embed.set_footer(text=f"Adó {m.ado_arany * 100:.0f}%, nyersanyag {m.nyersanyag_arany * 100:.0f}%, "
                                  f"ellenállás {m.ellenallas * 100:.0f}%. Vége: /rp-gm kivonulas")
            cim, leiras = f"🪖 Megszállás: {st.name}", (
                f"GM: {interaction.user.mention}\n{owner.tag} régiója, megszálló: {occ.tag}\n{embed.footer.text}")
        await interaction.followup.send(embed=embed)
        await send_audit_log(self.bot, cim, leiras, discord.Color.dark_red())

    @app_commands.command(name="kivonulas", description="GM: békebeli megszállás befejezése")
    @app_commands.describe(regio="A megszállt régió")
    @app_commands.autocomplete(regio=_regio_autocomplete)
    @gm_only()
    async def kivonulas(self, interaction: discord.Interaction, regio: str):
        from simulation.megszallas import regio_megszallasa
        from utils.audit import send_audit_log
        await interaction.response.defer()
        async with get_session() as session:
            st = await _regio(session, regio)
            m = await regio_megszallasa(session, st.id) if st else None
            if not m:
                return await interaction.followup.send("❌ Ez a régió most nincs békebeli megszállás alatt.")
            gs = await session.scalar(select(GameState).limit(1))
            m.vege_kor = gs.current_round if gs else 0
            owner, occ = await session.get(Country, m.owner_id), await session.get(Country, m.occupier_id)
            szoveg = f"{occ.name} csapatai kivonultak innen: {st.name} ({owner.name})."
            for c in (owner, occ):
                session.add(RoundLog(round_number=m.vege_kor, country_id=c.id, event_type="OCCUPATION", description=szoveg))
            await session.commit()
        await interaction.followup.send(f"🏳️ {szoveg}")
        await send_audit_log(self.bot, "🏳️ Kivonulás", f"GM: {interaction.user.mention}\n{szoveg}", discord.Color.green())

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
