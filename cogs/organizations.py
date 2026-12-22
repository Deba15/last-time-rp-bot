from typing import Optional, List
import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy import (
    Column,
    Integer,
    BigInteger,
    Float,
    String,
    Boolean,
    ForeignKey,
    JSON,
    UniqueConstraint,
    select,
)
from sqlalchemy.ext.asyncio import AsyncSession

from database.engine import engine, get_session
from database.models import Base, Country, GameState, Modifier, RoundLog
from cogs.country import country_autocomplete
from utils.formatters import nevelo, format_currency
from utils.audit import send_audit_log
from simulation.utils import clamp


# =====================================================================
# ADATBÁZIS MODELLEK (Nemzetközi Szervezetek és Szövetségi Blokkok)
# =====================================================================

class Organization(Base):
    __tablename__ = "organizations"

    id = Column(Integer, primary_key=True)
    tag = Column(String(16), unique=True, index=True, nullable=False)
    name = Column(String(100), unique=True, nullable=False)
    org_type = Column(String(32), default="alliance")  # global / military_alliance / economic_union
    leader_country_id = Column(Integer, ForeignKey("countries.id"), nullable=False)
    discord_role_id = Column(BigInteger, nullable=True)
    dues_rate = Column(Float, default=0.005)  # 0.0 .. 0.03 (max 3% GDP/kör az infláció ellen)
    treasury = Column(Float, default=0.0)
    description = Column(String(300), default="")
    is_active = Column(Boolean, default=True)


class OrganizationMember(Base):
    __tablename__ = "organization_members"
    __table_args__ = (UniqueConstraint("org_id", "country_id", name="uq_org_member"),)

    id = Column(Integer, primary_key=True)
    org_id = Column(Integer, ForeignKey("organizations.id"), index=True, nullable=False)
    country_id = Column(Integer, ForeignKey("countries.id"), index=True, nullable=False)
    role = Column(String(20), default="member")  # leader / council / member
    joined_round = Column(Integer, default=1)


class OrganizationResolution(Base):
    __tablename__ = "organization_resolutions"

    id = Column(Integer, primary_key=True)
    org_id = Column(Integer, ForeignKey("organizations.id"), index=True, nullable=False)
    proposer_country_id = Column(Integer, ForeignKey("countries.id"), nullable=False)
    res_type = Column(String(32), nullable=False)  # sanction / grant_funds / military_aid / kick_member / dues_change / custom
    title = Column(String(200), nullable=False)
    target_country_id = Column(Integer, ForeignKey("countries.id"), nullable=True)
    amount = Column(Float, default=0.0)
    status = Column(String(20), default="voting")  # voting / passed / rejected
    created_round = Column(Integer, default=1)
    yes_votes = Column(JSON, default=list)
    no_votes = Column(JSON, default=list)
    abstain_votes = Column(JSON, default=list)


ORG_TYPE_LABELS = {
    "global": "🌐 Nemzetközi világszervezet (pl. ENSZ / Népszövetség)",
    "military_alliance": "🛡️ Katonai védelmi szövetség",
    "economic_union": "💶 Gazdasági és vámunió",
}

ORG_TYPE_PASSIVE_MODS = {
    "global": [("STABILITY", 0.01)],
    "military_alliance": [("MILITARY", 0.03)],
    "economic_union": [("TRADE", 0.025), ("GROWTH", 0.005)],
}


# =====================================================================
# SEGÉDFÜGGVÉNYEK ÉS DISCORD RANG-SZINKRONIZÁCIÓ
# =====================================================================

async def sync_member_discord_role(
    guild: discord.Guild | None,
    user_id: int | None,
    role_id: int | None,
    add: bool,
) -> None:
    if not guild or not user_id or not role_id:
        return
    role = guild.get_role(int(role_id))
    if not role:
        return
    member = guild.get_member(int(user_id))
    if not member:
        try:
            member = await guild.fetch_member(int(user_id))
        except Exception:
            return
    try:
        if add and role not in member.roles:
            await member.add_roles(role, reason="Szervezeti tagság aktiválva")
        elif not add and role in member.roles:
            await member.remove_roles(role, reason="Szervezeti tagság megszűnt")
    except discord.Forbidden:
        pass


async def apply_org_membership_modifiers(
    session: AsyncSession, org: Organization, country_id: int, current_round: int
) -> None:
    marker = f"[ORG_MEMBER:{org.id}]"
    existing = await session.scalar(
        select(Modifier).where(
            Modifier.country_id == country_id,
            Modifier.is_active == True,
            Modifier.description.contains(marker),
        )
    )
    if existing:
        return
    for mod_type, val in ORG_TYPE_PASSIVE_MODS.get(org.org_type, []):
        session.add(
            Modifier(
                country_id=country_id,
                name=f"{org.tag} tagság",
                modifier_type=mod_type,
                value=val,
                description=f"{marker} {org.name} tagsági bónusz",
                applied_round=current_round,
                expires_round=None,
                is_active=True,
            )
        )


async def remove_org_membership_modifiers(
    session: AsyncSession, org_id: int, country_id: int
) -> None:
    marker = f"[ORG_MEMBER:{org_id}]"
    mods = (
        await session.scalars(
            select(Modifier).where(
                Modifier.country_id == country_id,
                Modifier.is_active == True,
                Modifier.description.contains(marker),
            )
        )
    ).all()
    for m in mods:
        m.is_active = False


async def process_organizations_round(session: AsyncSession, current_round: int) -> None:
    """Körzáráskor beszedi a GDP-arányos tagdíjakat (csak pozitív kincstárral rendelkező tagoktól)."""
    orgs = (await session.scalars(select(Organization).where(Organization.is_active == True))).all()
    for org in orgs:
        rate = clamp(float(org.dues_rate or 0.0), 0.0, 0.03)
        if rate <= 0.0:
            continue
        members = (
            await session.scalars(
                select(OrganizationMember).where(OrganizationMember.org_id == org.id)
            )
        ).all()
        collected = 0.0
        for m in members:
            country = await session.scalar(select(Country).where(Country.id == m.country_id))
            if not country or (country.treasury or 0.0) <= 0.0:
                continue
            due = min(float(country.treasury), max(0.0, float(country.gdp or 0.0) * rate))
            if due > 0.0:
                country.treasury -= due
                collected += due
        if collected > 0.0:
            org.treasury = (org.treasury or 0.0) + collected


# =====================================================================
# INTERAKTÍV NÉZETEK (Meghívó és Határozati Szavazás)
# =====================================================================

class OrgInviteView(discord.ui.View):
    def __init__(
        self,
        bot: commands.Bot,
        org_id: int,
        org_tag: str,
        org_name: str,
        target_country_id: int,
        target_country_name: str,
        target_user_id: int,
    ):
        super().__init__(timeout=600)
        self.bot = bot
        self.org_id = org_id
        self.org_tag = org_tag
        self.org_name = org_name
        self.target_country_id = target_country_id
        self.target_country_name = target_country_name
        self.target_user_id = target_user_id

    @discord.ui.button(label="Csatlakozás elfogadása", style=discord.ButtonStyle.success)
    async def accept(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.target_user_id:
            return await interaction.response.send_message(
                "Csak a meghívott ország vezetője fogadhatja el a meghívást.", ephemeral=True
            )

        async with get_session() as session:
            org = await session.scalar(select(Organization).where(Organization.id == self.org_id, Organization.is_active == True))
            if not org:
                return await interaction.response.send_message("A szervezet már nem aktív.", ephemeral=True)

            exists = await session.scalar(
                select(OrganizationMember).where(
                    OrganizationMember.org_id == org.id,
                    OrganizationMember.country_id == self.target_country_id,
                )
            )
            if exists:
                return await interaction.response.send_message("Már tagja vagy ennek a szervezetnek.", ephemeral=True)

            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1
            session.add(
                OrganizationMember(
                    org_id=org.id,
                    country_id=self.target_country_id,
                    role="member",
                    joined_round=rnd,
                )
            )
            await apply_org_membership_modifiers(session, org, self.target_country_id, rnd)
            await session.commit()
            role_id = org.discord_role_id

        await sync_member_discord_role(interaction.guild, self.target_user_id, role_id, add=True)
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(
            content=f"✅ **{self.target_country_name}** csatlakozott {nevelo(self.org_name)} **{self.org_name} ({self.org_tag})** szervezethez.",
            view=self,
        )
        await send_audit_log(
            self.bot,
            f"🏛️ Új szervezeti tag: {self.org_tag}",
            f"**{self.target_country_name}** csatlakozott {nevelo(self.org_name)} **{self.org_name}** szervezethez.",
            discord.Color.green(),
        )
        self.stop()

    @discord.ui.button(label="Elutasítás", style=discord.ButtonStyle.danger)
    async def decline(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.target_user_id:
            return await interaction.response.send_message(
                "Csak a meghívott ország vezetője utasíthatja el a meghívást.", ephemeral=True
            )
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(
            content=f"❌ **{self.target_country_name}** elutasította {nevelo(self.org_name)} **{self.org_name}** meghívását.",
            view=self,
        )
        self.stop()


class ResolutionVoteView(discord.ui.View):
    def __init__(self, bot: commands.Bot, resolution_id: int, org_id: int):
        super().__init__(timeout=None)
        self.bot = bot
        self.resolution_id = resolution_id
        self.org_id = org_id

    async def _cast_vote(self, interaction: discord.Interaction, choice: str):
        async with get_session() as session:
            res = await session.scalar(
                select(OrganizationResolution).where(OrganizationResolution.id == self.resolution_id)
            )
            if not res or res.status != "voting":
                return await interaction.response.send_message("Ez a szavazás már lezárult.", ephemeral=True)

            country = await session.scalar(
                select(Country).where(Country.discord_user_id == interaction.user.id)
            )
            if not country:
                return await interaction.response.send_message("Nincs hozzád rendelt ország.", ephemeral=True)

            member = await session.scalar(
                select(OrganizationMember).where(
                    OrganizationMember.org_id == self.org_id,
                    OrganizationMember.country_id == country.id,
                )
            )
            if not member:
                return await interaction.response.send_message(
                    "Csak a szervezet tagállamai szavazhatnak!", ephemeral=True
                )

            yes = list(res.yes_votes or [])
            no = list(res.no_votes or [])
            abs_v = list(res.abstain_votes or [])

            for lst in (yes, no, abs_v):
                if country.id in lst:
                    lst.remove(country.id)

            if choice == "yes":
                yes.append(country.id)
                label = "Mellette ✅"
            elif choice == "no":
                no.append(country.id)
                label = "Ellene ❌"
            else:
                abs_v.append(country.id)
                label = "Tartózkodik ⚪"

            res.yes_votes = yes
            res.no_votes = no
            res.abstain_votes = abs_v
            await session.commit()

            embed = interaction.message.embeds[0] if interaction.message.embeds else discord.Embed(title=res.title)
            if embed.fields:
                embed.set_field_at(
                    len(embed.fields) - 1,
                    name="📊 Állás",
                    value=f"✅ Mellette: **{len(yes)}** | ❌ Ellene: **{len(no)}** | ⚪ Tartózkodik: **{len(abs_v)}**",
                    inline=False,
                )

        await interaction.response.edit_message(embed=embed, view=self)
        await interaction.followup.send(f"Szavazatod rögzítve ({country.tag}): **{label}**", ephemeral=True)

    @discord.ui.button(label="Mellette", style=discord.ButtonStyle.success, emoji="✅")
    async def vote_yes(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._cast_vote(interaction, "yes")

    @discord.ui.button(label="Ellene", style=discord.ButtonStyle.danger, emoji="❌")
    async def vote_no(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._cast_vote(interaction, "no")

    @discord.ui.button(label="Tartózkodik", style=discord.ButtonStyle.secondary, emoji="⚪")
    async def vote_abstain(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._cast_vote(interaction, "abstain")

    @discord.ui.button(label="Szavazás lezárása", style=discord.ButtonStyle.primary, emoji="🔒")
    async def close_vote(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with get_session() as session:
            res = await session.scalar(
                select(OrganizationResolution).where(OrganizationResolution.id == self.resolution_id)
            )
            org = await session.scalar(select(Organization).where(Organization.id == self.org_id))
            if not res or not org or res.status != "voting":
                return await interaction.response.send_message("A szavazás már lezárult.", ephemeral=True)

            caller = await session.scalar(select(Country).where(Country.discord_user_id == interaction.user.id))
            is_gm = any(r.name in ("GM", "Game Master", "Admin") for r in getattr(interaction.user, "roles", []))
            if not is_gm and (not caller or caller.id not in (org.leader_country_id, res.proposer_country_id)):
                return await interaction.response.send_message(
                    "Csak a szervezet elnöke, az előterjesztő vagy egy GM zárhatja le a szavazást.",
                    ephemeral=True,
                )

            yes_cnt = len(res.yes_votes or [])
            no_cnt = len(res.no_votes or [])
            passed = yes_cnt > no_cnt
            res.status = "passed" if passed else "rejected"

            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1
            outcome_note = ""
            kicked_user_id = None
            role_id = org.discord_role_id

            if passed:
                target = (
                    await session.scalar(select(Country).where(Country.id == res.target_country_id))
                    if res.target_country_id
                    else None
                )
                if res.res_type == "sanction" and target:
                    session.add(
                        Modifier(
                            country_id=target.id,
                            name=f"{org.tag} Gazdasági szankciók",
                            modifier_type="TRADE",
                            value=-0.04,
                            description=f"[ORG_SANCTION:{org.tag}] {res.title}",
                            applied_round=rnd,
                            expires_round=rnd + 3,
                            is_active=True,
                        )
                    )
                    session.add(
                        Modifier(
                            country_id=target.id,
                            name=f"{org.tag} Kereskedelmi embargó",
                            modifier_type="GROWTH",
                            value=-0.015,
                            description=f"[ORG_SANCTION:{org.tag}] {res.title}",
                            applied_round=rnd,
                            expires_round=rnd + 3,
                            is_active=True,
                        )
                    )
                    outcome_note = f"🚫 **{target.name} ({target.tag})** 3 körös gazdasági szankciókat kapott (-4% kereskedelem, -1.5% növekedés)."

                elif res.res_type == "grant_funds" and target:
                    payout = min(float(org.treasury or 0.0), max(0.0, float(res.amount or 0.0)))
                    if payout > 0:
                        org.treasury -= payout
                        target.treasury = (target.treasury or 0.0) + payout
                        outcome_note = f"💰 **{target.name}** {format_currency(payout, '$')} segélyt kapott a közös kasszából."
                    else:
                        outcome_note = "⚠️ A szervezet kasszájában nem volt fedezet a kifizetéshez."

                elif res.res_type == "military_aid" and target:
                    cost = max(0.0, float(res.amount or 0.0))
                    if (org.treasury or 0.0) >= cost:
                        org.treasury -= cost
                        session.add(
                            Modifier(
                                country_id=target.id,
                                name=f"{org.tag} Katonai segélyprogram",
                                modifier_type="MILITARY",
                                value=0.05,
                                description=f"[ORG_AID:{org.tag}] {res.title}",
                                applied_round=rnd,
                                expires_round=rnd + 2,
                                is_active=True,
                            )
                        )
                        outcome_note = f"🛡️ **{target.name}** 2 körös katonai támogatást (+5% haderő) kapott."
                    else:
                        outcome_note = "⚠️ Nincs elég fedezet a közös kasszában a katonai segélyhez."

                elif res.res_type == "kick_member" and target and target.id != org.leader_country_id:
                    mem = await session.scalar(
                        select(OrganizationMember).where(
                            OrganizationMember.org_id == org.id,
                            OrganizationMember.country_id == target.id,
                        )
                    )
                    if mem:
                        await session.delete(mem)
                        await remove_org_membership_modifiers(session, org.id, target.id)
                        kicked_user_id = target.discord_user_id
                        outcome_note = f"👢 **{target.name} ({target.tag})** kizárásra került a szervezetből."

                elif res.res_type == "dues_change":
                    new_rate = clamp(float(res.amount or 0.0) / 100.0, 0.0, 0.03)
                    org.dues_rate = new_rate
                    outcome_note = f"📑 Az új körönkénti tagdíj: **{new_rate * 100:.2f}% GDP**."

                else:
                    outcome_note = "📜 A határozat életbe lépett."

                session.add(
                    RoundLog(
                        round_number=rnd,
                        country_id=org.leader_country_id,
                        event_type="ORG_RESOLUTION",
                        description=f"[{org.tag}] Elfogadott határozat: {res.title} ({yes_cnt}-{no_cnt})",
                    )
                )

            await session.commit()

        if kicked_user_id:
            await sync_member_discord_role(interaction.guild, kicked_user_id, role_id, add=False)

        for item in self.children:
            item.disabled = True

        status_title = "✅ A határozatot elfogadták" if passed else "❌ A határozatot elutasították"
        embed = interaction.message.embeds[0] if interaction.message.embeds else discord.Embed(title=res.title)
        embed.color = discord.Color.green() if passed else discord.Color.red()
        embed.add_field(
            name=status_title,
            value=f"Végeredmény: **{yes_cnt} mellette / {no_cnt} ellene**\n{outcome_note}",
            inline=False,
        )
        await interaction.response.edit_message(embed=embed, view=self)
        await send_audit_log(
            self.bot,
            f"🏛️ {org.tag} — {status_title}",
            f"**{res.title}**\nEredmény: {yes_cnt}–{no_cnt}\n{outcome_note}",
            embed.color,
        )
        self.stop()


# =====================================================================
# DISCORD COG ÉS SLASH PARANCSOK (/szervezet)
# =====================================================================

class OrganizationsCog(
    commands.GroupCog,
    group_name="szervezet",
    description="Nemzetközi szervezetek, szövetségi blokkok, szavazások és szankciók",
):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def _get_player_country(self, session: AsyncSession, user_id: int) -> Optional[Country]:
        return await session.scalar(select(Country).where(Country.discord_user_id == user_id))

    @app_commands.command(name="lista", description="Aktív nemzetközi szervezetek és szövetségi blokkok listája")
    async def lista(self, interaction: discord.Interaction):
        async with get_session() as session:
            orgs = (await session.scalars(select(Organization).where(Organization.is_active == True))).all()
            if not orgs:
                return await interaction.response.send_message(
                    "Jelenleg nincs alapított nemzetközi szervezet. Alapítani a `/szervezet alapit` paranccsal lehet."
                )

            embed = discord.Embed(title="🌐 Nemzetközi szervezetek és szövetségek", color=discord.Color.blue())
            for org in orgs[:15]:
                members = (
                    await session.scalars(select(OrganizationMember).where(OrganizationMember.org_id == org.id))
                ).all()
                t_label = ORG_TYPE_LABELS.get(org.org_type, org.org_type)
                embed.add_field(
                    name=f"{org.name} (`{org.tag}`) — {len(members)} tag",
                    value=(
                        f"• **Típus:** {t_label}\n"
                        f"• **Közös kassza:** {format_currency(org.treasury or 0.0, '$')} | "
                        f"**Tagdíj:** `{(org.dues_rate or 0.0) * 100:.2f}% GDP/kör`"
                    ),
                    inline=False,
                )
            await interaction.response.send_message(embed=embed)

    @app_commands.command(name="info", description="Egy nemzetközi szervezet részletes adatai és tagállamai")
    async def info(self, interaction: discord.Interaction, org_tag: str):
        async with get_session() as session:
            org = await session.scalar(
                select(Organization).where(Organization.tag == org_tag.upper(), Organization.is_active == True)
            )
            if not org:
                return await interaction.response.send_message("Nem található ilyen szervezet.", ephemeral=True)

            members = (
                await session.scalars(select(OrganizationMember).where(OrganizationMember.org_id == org.id))
            ).all()
            countries_map = {c.id: c for c in (await session.scalars(select(Country))).all()}

            member_lines = []
            for m in members:
                c = countries_map.get(m.country_id)
                c_name = f"{c.name} (`{c.tag}`)" if c else f"ID {m.country_id}"
                badge = "👑 Elnök" if m.role == "leader" else "🏛️ Tagállam"
                member_lines.append(f"• {badge}: {c_name}")

            embed = discord.Embed(
                title=f"🏛️ {org.name} ({org.tag})",
                description=org.description or ORG_TYPE_LABELS.get(org.org_type, org.org_type),
                color=discord.Color.gold(),
            )
            embed.add_field(name="Típus", value=ORG_TYPE_LABELS.get(org.org_type, org.org_type), inline=False)
            embed.add_field(name="Közös kassza", value=format_currency(org.treasury or 0.0, "$"), inline=True)
            embed.add_field(name="Tagdíj", value=f"{(org.dues_rate or 0.0) * 100:.2f}% GDP/kör", inline=True)
            embed.add_field(
                name=f"Tagállamok ({len(member_lines)})",
                value="\n".join(member_lines)[:1024] or "Nincs tag.",
                inline=False,
            )
            await interaction.response.send_message(embed=embed)

    @app_commands.command(name="alapit", description="Új nemzetközi szervezet vagy szövetségi blokk alapítása")
    @app_commands.choices(
        tipus=[
            app_commands.Choice(name="🌐 Világszervezet (ENSZ / Népszövetség)", value="global"),
            app_commands.Choice(name="🛡️ Katonai védelmi szövetség", value="military_alliance"),
            app_commands.Choice(name="💶 Gazdasági és vámunió", value="economic_union"),
        ]
    )
    async def alapit(
        self,
        interaction: discord.Interaction,
        tag: str,
        nev: str,
        tipus: str,
        tagdij_szazalek: float = 0.5,
        leiras: str = "",
    ):
        clean_tag = tag.strip().upper()
        if clean_tag == "NSZ" or "népszövets" in nev.lower():
            return await interaction.response.send_message(
                "🕊️ A Népszövetséget a GM hozza létre: `/nepszovetseg gm_letrehoz`.", ephemeral=True)
        if len(clean_tag) < 2 or len(clean_tag) > 12:
            return await interaction.response.send_message("A rövidítés 2–12 karakter hosszú legyen.", ephemeral=True)

        dues_rate = clamp(tagdij_szazalek / 100.0, 0.0, 0.03)
        founding_cost = 2500.0

        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message("Nincs hozzád rendelt ország.", ephemeral=True)

            if (country.treasury or 0.0) < founding_cost:
                return await interaction.response.send_message(
                    f"❌ Nem sikerült megalapítani: az alapítás {format_currency(founding_cost, country.currency_symbol)}, a kincstárban {format_currency(country.treasury or 0.0, country.currency_symbol)} van.",
                    ephemeral=True,
                )

            dup = await session.scalar(
                select(Organization).where((Organization.tag == clean_tag) | (Organization.name == nev.strip()))
            )
            if dup:
                return await interaction.response.send_message("Már létezik ilyen nevű vagy rövidítésű szervezet.", ephemeral=True)

            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1

            country.treasury -= founding_cost
            org = Organization(
                tag=clean_tag,
                name=nev.strip()[:100],
                org_type=tipus,
                leader_country_id=country.id,
                dues_rate=dues_rate,
                treasury=founding_cost,  # Az alapítási tőke bekerül a közös kasszába
                description=leiras[:300],
                is_active=True,
            )
            session.add(org)
            await session.flush()

            session.add(
                OrganizationMember(
                    org_id=org.id,
                    country_id=country.id,
                    role="leader",
                    joined_round=rnd,
                )
            )
            await apply_org_membership_modifiers(session, org, country.id, rnd)
            await session.commit()

        await send_audit_log(
            self.bot,
            f"🏛️ Új szervezet alapítva: {nev} ({clean_tag})",
            f"Alapító: {country.name} ({country.tag})\nTípus: {ORG_TYPE_LABELS.get(tipus, tipus)}",
            discord.Color.gold(),
        )
        await interaction.response.send_message(
            f"🏛️ **{country.name}** megalapította {nevelo(nev)} **{nev} (`{clean_tag}`)** szervezetet.\n"
            f"• Induló közös kassza: {format_currency(founding_cost, '$')} | Tagdíj: `{dues_rate * 100:.2f}% GDP/kör`"
        )

    @app_commands.command(name="meghiv", description="Ország meghívása a szervezetbe (interaktív elfogadással)")
    @app_commands.autocomplete(country_tag=country_autocomplete)
    async def meghiv(self, interaction: discord.Interaction, org_tag: str, country_tag: str):
        if org_tag.upper() == "NSZ":
            return await interaction.response.send_message("🕊️ A felvételről a Közgyűlés szavaz: `/nepszovetseg felvetel`.", ephemeral=True)
        async with get_session() as session:
            inviter = await self._get_player_country(session, interaction.user.id)
            if not inviter:
                return await interaction.response.send_message("Nincs hozzád rendelt ország.", ephemeral=True)

            org = await session.scalar(
                select(Organization).where(Organization.tag == org_tag.upper(), Organization.is_active == True)
            )
            if not org:
                return await interaction.response.send_message("Szervezet nem található.", ephemeral=True)

            if org.leader_country_id != inviter.id:
                return await interaction.response.send_message("Csak a szervezet elnöke hívhat meg új tagokat.", ephemeral=True)

            target = await session.scalar(select(Country).where(Country.tag == country_tag.upper()))
            if not target:
                return await interaction.response.send_message("A célország nem található.", ephemeral=True)

            already = await session.scalar(
                select(OrganizationMember).where(
                    OrganizationMember.org_id == org.id,
                    OrganizationMember.country_id == target.id,
                )
            )
            if already:
                return await interaction.response.send_message("Ez az ország már tagja a szervezetnek.", ephemeral=True)

            if not target.discord_user_id:   # AI-ország: azonnal dönt
                from simulation.ai_diplomacia import KELL, ai_dontes
                await interaction.response.defer()
                gs = await session.scalar(select(GameState).limit(1))
                rnd = gs.current_round if gs else 1
                d = await ai_dontes(session, inviter, target, rnd, org)
                if not d.igen:
                    return await interaction.followup.send(
                        f"❌ **{target.name}** (AI) nem lép be ide: **{org.name}**.\n{d.szoveg()}\n"
                        + (f"Összesen {d.pont} pont, {KELL} kellene. Amíg a helyzet nem változik, a válasz is ugyanez." if d.pont > 0 else ""))
                session.add(OrganizationMember(org_id=org.id, country_id=target.id, role="member", joined_round=rnd))
                await apply_org_membership_modifiers(session, org, target.id, rnd)
                szoveg = f"✅ **{target.name}** (AI) belépett ide: **{org.name} ({org.tag})**.\n{d.szoveg()}"
                await session.commit()
                await interaction.followup.send(szoveg)
                return await send_audit_log(self.bot, f"🏛️ Új szervezeti tag: {org_tag.upper()}", szoveg, discord.Color.green())

        view = OrgInviteView(
            bot=self.bot,
            org_id=org.id,
            org_tag=org.tag,
            org_name=org.name,
            target_country_id=target.id,
            target_country_name=target.name,
            target_user_id=target.discord_user_id,
        )
        await interaction.response.send_message(
            f"📨 <@{target.discord_user_id}>: **{inviter.name}** meghívta **{target.name}** országot {nevelo(org.name)} "
            f"**{org.name} (`{org.tag}`)** szervezetbe!",
            view=view,
        )

    @app_commands.command(name="kilep", description="Kilépés egy nemzetközi szervezetből")
    async def kilep(self, interaction: discord.Interaction, org_tag: str):
        if org_tag.upper() == "NSZ":
            return await interaction.response.send_message("🕊️ Innen a `/nepszovetseg kilep` paranccsal lehet kilépni.", ephemeral=True)
        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message("Nincs hozzád rendelt ország.", ephemeral=True)

            org = await session.scalar(
                select(Organization).where(Organization.tag == org_tag.upper(), Organization.is_active == True)
            )
            if not org:
                return await interaction.response.send_message("Szervezet nem található.", ephemeral=True)

            mem = await session.scalar(
                select(OrganizationMember).where(
                    OrganizationMember.org_id == org.id,
                    OrganizationMember.country_id == country.id,
                )
            )
            if not mem:
                return await interaction.response.send_message("Nem vagy tagja ennek a szervezetnek.", ephemeral=True)

            if org.leader_country_id == country.id:
                return await interaction.response.send_message(
                    "Elnökként nem léphetsz ki. Előbb add át az elnökséget, vagy egy GM-mel zárasd le a szervezetet.",
                    ephemeral=True,
                )

            await session.delete(mem)
            await remove_org_membership_modifiers(session, org.id, country.id)
            await session.commit()
            role_id = org.discord_role_id

        await sync_member_discord_role(interaction.guild, interaction.user.id, role_id, add=False)
        await interaction.response.send_message(
            f"🚪 **{country.name}** kilépett {nevelo(org.name)} **{org.name} (`{org.tag}`)** szervezetből."
        )

    @app_commands.command(name="befizetes", description="Önkéntes tőkebefizetés a szervezet közös kasszájába")
    async def befizetes(self, interaction: discord.Interaction, org_tag: str, osszeg: float):
        if osszeg <= 0:
            return await interaction.response.send_message("Az összeg legyen nagyobb 0-nál.", ephemeral=True)

        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message("Nincs hozzád rendelt ország.", ephemeral=True)

            org = await session.scalar(
                select(Organization).where(Organization.tag == org_tag.upper(), Organization.is_active == True)
            )
            if not org:
                return await interaction.response.send_message("Szervezet nem található.", ephemeral=True)

            if (country.treasury or 0.0) < osszeg:
                return await interaction.response.send_message("Nincs elég fedezet a kincstáradban.", ephemeral=True)

            country.treasury -= osszeg
            org.treasury = (org.treasury or 0.0) + osszeg
            await session.commit()

        await interaction.response.send_message(
            f"💳 **{country.name}** {format_currency(osszeg, '$')} összeggel támogatta {nevelo(org.name)} **{org.name} (`{org.tag}`)** közös kasszáját."
        )

    @app_commands.command(name="hatarozat", description="Határozati javaslat és élő szavazás indítása a szervezetben")
    @app_commands.autocomplete(cel_orszag=country_autocomplete)
    @app_commands.choices(
        tipus=[
            app_commands.Choice(name="🚫 Gazdasági szankciók kivetése (-4% kereskedelem, -1.5% növekedés)", value="sanction"),
            app_commands.Choice(name="💰 Pénzügyi segély kiutalása a közös kasszából", value="grant_funds"),
            app_commands.Choice(name="🛡️ Katonai segélyprogram (+5% haderő, a közös kasszából)", value="military_aid"),
            app_commands.Choice(name="👢 Tagállam kizárása", value="kick_member"),
            app_commands.Choice(name="📑 Tagdíj mértékének módosítása (0–3%)", value="dues_change"),
            app_commands.Choice(name="📜 Egyedi politikai / békefenntartó határozat", value="custom"),
        ]
    )
    async def hatarozat(
        self,
        interaction: discord.Interaction,
        org_tag: str,
        tipus: str,
        cim: str,
        cel_orszag: str | None = None,
        osszeg: float = 0.0,
    ):
        if org_tag.upper() == "NSZ":
            return await interaction.response.send_message(
                "🕊️ A Népszövetségnek saját parancsai vannak: `/nepszovetseg panasz`, `szankcio`, `hatarozat`.", ephemeral=True)
        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message("Nincs hozzád rendelt ország.", ephemeral=True)

            org = await session.scalar(
                select(Organization).where(Organization.tag == org_tag.upper(), Organization.is_active == True)
            )
            if not org:
                return await interaction.response.send_message("Szervezet nem található.", ephemeral=True)

            member = await session.scalar(
                select(OrganizationMember).where(
                    OrganizationMember.org_id == org.id,
                    OrganizationMember.country_id == country.id,
                )
            )
            if not member:
                return await interaction.response.send_message("Csak tagállam nyújthat be határozatot.", ephemeral=True)

            target = None
            if cel_orszag:
                target = await session.scalar(select(Country).where(Country.tag == cel_orszag.upper()))
                if not target:
                    return await interaction.response.send_message("A célország nem található.", ephemeral=True)

            if tipus in ("sanction", "grant_funds", "military_aid", "kick_member") and not target:
                return await interaction.response.send_message(
                    "Ehhez a határozattípushoz meg kell adnod a `cel_orszag` mezőt!", ephemeral=True
                )

            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1

            res = OrganizationResolution(
                org_id=org.id,
                proposer_country_id=country.id,
                res_type=tipus,
                title=cim[:200],
                target_country_id=target.id if target else None,
                amount=max(0.0, osszeg),
                status="voting",
                created_round=rnd,
                yes_votes=[country.id],
                no_votes=[],
                abstain_votes=[],
            )
            session.add(res)
            await session.commit()

        embed = discord.Embed(
            title=f"🗳️ [{org.tag}] Határozati javaslat #{res.id}: {cim}",
            description=f"Előterjesztő: **{country.name} ({country.tag})**",
            color=discord.Color.blurple(),
        )
        if target:
            embed.add_field(name="Érintett ország", value=f"{target.name} ({target.tag})", inline=True)
        if osszeg > 0:
            val_txt = f"{osszeg:.2f}%" if tipus == "dues_change" else format_currency(osszeg, "$")
            embed.add_field(name="Összeg / mérték", value=val_txt, inline=True)
        embed.add_field(
            name="📊 Állás",
            value="✅ Mellette: **1** | ❌ Ellene: **0** | ⚪ Tartózkodik: **0**",
            inline=False,
        )

        view = ResolutionVoteView(self.bot, res.id, org.id)
        await interaction.response.send_message(embed=embed, view=view)

    @app_commands.command(name="rang_beallitas", description="Automatikus Discord-rang összekötése a szervezet tagjaival")
    async def rang_beallitas(self, interaction: discord.Interaction, org_tag: str, rang: discord.Role):
        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            org = await session.scalar(
                select(Organization).where(Organization.tag == org_tag.upper(), Organization.is_active == True)
            )
            if not org:
                return await interaction.response.send_message("Szervezet nem található.", ephemeral=True)

            is_gm = any(r.name in ("GM", "Game Master", "Admin") for r in getattr(interaction.user, "roles", []))
            if not is_gm and (not country or org.leader_country_id != country.id):
                return await interaction.response.send_message(
                    "Csak a szervezet elnöke vagy GM állíthat be Discord-rangot.", ephemeral=True
                )

            org.discord_role_id = rang.id
            members = (
                await session.scalars(select(OrganizationMember).where(OrganizationMember.org_id == org.id))
            ).all()
            user_ids = []
            for m in members:
                c = await session.scalar(select(Country).where(Country.id == m.country_id))
                if c and c.discord_user_id:
                    user_ids.append(c.discord_user_id)
            await session.commit()

        for uid in user_ids:
            await sync_member_discord_role(interaction.guild, uid, rang.id, add=True)

        await interaction.response.send_message(
            f"🎭 {nevelo(org.name, True)} **{org.name} (`{org.tag}`)** szervezet rangja mostantól: {rang.mention}"
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(OrganizationsCog(bot))