from simulation.utils import nz
import datetime
from typing import Dict, Any, List, Optional

import discord
from discord.ext import commands
from discord import app_commands
from sqlalchemy import Column, Integer, Float, String, Boolean, ForeignKey, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from database.engine import engine, get_session
from database.models import Base, Country, Modifier, GameState, InternalAffair, RoundLog
from cogs.country import country_autocomplete
from utils.audit import send_audit_log
from utils.permissions import gm_only, is_gm, is_admin
from simulation.utils import clamp
from utils.formatters import format_currency

try:
    from cogs.economy_actions import RoundInvestment
except ImportError:
    RoundInvestment = None  # type: ignore


# =====================================================================
# ADATBÁZIS MODELL ÉS SQLITE MIGRÁCIÓ (1921–1949 Belpolitika)
# =====================================================================

class PoliticalProfile(Base):
    __tablename__ = "political_profiles"

    id = Column(Integer, primary_key=True)
    country_id = Column(Integer, ForeignKey("countries.id"), unique=True, index=True, nullable=False)
    political_power = Column(Float, default=50.0)  # 0 .. 200 PP
    ruling_party = Column(String, default="Nemzeti Kormány")
    opposition_strength = Column(Float, default=0.20)  # 0.0 .. 1.0
    last_emergency_round = Column(Integer, default=-10)


async def ensure_internal_affairs_schema() -> None:
    """Biztonságos SQLite sémabővítés a meglévő game.db törlése nélkül."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

        ia_cols = {
            row[1]
            for row in (await conn.execute(text("PRAGMA table_info(internal_affairs)"))).fetchall()
        }
        if ia_cols:
            if "channel_id" not in ia_cols:
                await conn.execute(text("ALTER TABLE internal_affairs ADD COLUMN channel_id BIGINT"))
            if "message_id" not in ia_cols:
                await conn.execute(text("ALTER TABLE internal_affairs ADD COLUMN message_id BIGINT"))
            if "is_secret" not in ia_cols:
                await conn.execute(text("ALTER TABLE internal_affairs ADD COLUMN is_secret BOOLEAN DEFAULT 0"))

        pp_cols = {
            row[1]
            for row in (await conn.execute(text("PRAGMA table_info(political_profiles)"))).fetchall()
        }
        if pp_cols and "last_emergency_round" not in pp_cols:
            await conn.execute(
                text("ALTER TABLE political_profiles ADD COLUMN last_emergency_round INTEGER DEFAULT -10")
            )


IDEOLOGY_CONFIG: Dict[str, Dict[str, Any]] = {
    "democracy": {
        "label": "🏛️ Parlamentáris demokrácia",
        "desc": "Szabad sajtó, többpártrendszer és erős tudományos élet (+5% Kutatás, +3% Kereskedelem).",
        "mods": [("TECH_RESEARCH", 0.05), ("TRADE", 0.03)],
    },
    "fascism": {
        "label": "🦅 Totalitárius nacionalizmus / fasizmus",
        "desc": "Egypárti vezérelv, revizionista mozgósítás (+10% Haderő, +2% Növekedés).",
        "mods": [("MILITARY", 0.10), ("GROWTH", 0.02)],
    },
    "communism": {
        "label": "☭ Kommunizmus / tanácsrendszer",
        "desc": "Államosított nehézipar (+8% Szektorbónusz, +3% Infra), de nyugati elszigeteltség (-5% Kereskedelem).",
        "mods": [("SECTOR_BONUS", 0.08), ("INFRASTRUCTURE", 0.03), ("TRADE", -0.05)],
    },
    "authoritarian": {
        "label": "👑 Autoriter kormányzás / monarchia",
        "desc": "Hagyományos államrend, erős végrehajtó hatalom (+5% Stabilitás, +3% Adóhatékonyság).",
        "mods": [("STABILITY", 0.05), ("TAX_EFFICIENCY", 0.03)],
    },
}

# Szigorúan korlátozott szükségállapoti vészrendeletek (csak válsághelyzetben aktiválhatók!)
EMERGENCY_DECREES: Dict[str, Dict[str, Any]] = {
    "martial_law": {
        "name": "🚨 Statárium és szükségállapot",
        "pp_cost": 55.0,
        "treasury_ratio": 0.03,
        "effect_desc": "Stabilitás +8.0%, Ellenzék -6%, DE -2.0% GDP növekedés 2 körre",
    },
    "anti_corruption_tribunal": {
        "name": "⚖️ Rendkívüli korrupcióellenes törvényszék",
        "pp_cost": 50.0,
        "treasury_ratio": 0.025,
        "effect_desc": "Korrupció -7.0%, DE -3.0% átmeneti stabilitásvesztés",
    },
    "crisis_relief": {
        "name": "🍞 Rendkívüli élelmiszer- és segélyosztás",
        "pp_cost": 45.0,
        "treasury_ratio": 0.04,
        "effect_desc": "Stabilitás +6.5% (magas kincstári költség: GDP 4%-a)",
    },
}


async def get_or_create_political_profile(session: AsyncSession, country_id: int) -> PoliticalProfile:
    prof = await session.scalar(select(PoliticalProfile).where(PoliticalProfile.country_id == country_id))
    if not prof:
        prof = PoliticalProfile(country_id=country_id, political_power=50.0)
        session.add(prof)
        await session.flush()
    return prof


async def sync_ideology_modifiers(session: AsyncSession, country: Country, current_round: int) -> None:
    """Frissíti az ország államformájához tartozó állandó ideológiai módosítókat."""
    old_mods = (
        await session.execute(
            select(Modifier).where(
                Modifier.country_id == country.id,
                Modifier.is_active == True,
                Modifier.name.like("[IDEOLOGY]%"),
            )
        )
    ).scalars().all()
    for m in old_mods:
        m.is_active = False

    key = (country.government_type or "democracy").lower()
    if key == "monarchy":
        key = "authoritarian"
    cfg = IDEOLOGY_CONFIG.get(key, IDEOLOGY_CONFIG["democracy"])
    for mod_type, val in cfg["mods"]:
        session.add(
            Modifier(
                country_id=country.id,
                name=f"[IDEOLOGY] {cfg['label']}",
                modifier_type=mod_type,
                value=val,
                description=cfg["desc"],
                applied_round=current_round,
                expires_round=None,
                is_active=True,
            )
        )


async def process_politics_round(session: AsyncSession, current_round: int) -> None:
    """Körzáráskor hívódik meg: Politikai Erő (PP) termelése és belpolitikai egyensúly."""
    countries = (await session.scalars(select(Country))).all()
    for c in countries:
        prof = await get_or_create_political_profile(session, c.id)
        stab = float(nz(c.stability, 0.5))
        corr = float(nz(c.corruption, 0.3))
        lit = float(c.literacy_rate or 0.5)
        opp = float(prof.opposition_strength or 0.2)

        pp_gain = 10.0 + (stab * 12.0) + (lit * 5.0) - (corr * 8.0) - (opp * 4.0)
        pp_gain = clamp(pp_gain, 3.0, 28.0)
        prof.political_power = clamp((prof.political_power or 50.0) + pp_gain, 0.0, 200.0)

        if stab < 0.35:
            prof.opposition_strength = clamp(opp + 0.05, 0.0, 1.0)
        elif stab > 0.65:
            prof.opposition_strength = clamp(opp - 0.02, 0.05, 1.0)


# =====================================================================
# SEGÉDFÜGGVÉNYEK: TÖBB ÜZENET ÖSSZEFŰZÉSE ÉS HOSSZÚ RP MEGJELENÍTÉS
# =====================================================================

async def stitch_rp_messages(target_message: discord.Message) -> tuple[str, int]:
    """
    Összefűzi ugyanattól a szerzőtől az egymás után (20 percen belül) írt üzeneteket,
    így a több üzenetre bontott RP-posztok is egyben kerülnek be.
    """
    chunks: List[discord.Message] = [target_message]
    channel = target_message.channel
    author_id = target_message.author.id
    last_time = target_message.created_at

    try:
        async for prev in channel.history(limit=20, before=target_message):
            if prev.author.id != author_id:
                break
            if (last_time - prev.created_at).total_seconds() > 1200:
                break
            if prev.content and prev.content.strip():
                chunks.append(prev)
                last_time = prev.created_at
    except (discord.Forbidden, discord.HTTPException):
        pass

    chunks.reverse()
    full_text = "\n\n".join(m.content.strip() for m in chunks if m.content and m.content.strip())
    if not full_text:
        full_text = "(Melléklet / beágyazott tartalom)"
    return full_text, len(chunks)


MIN_BELUGY_HOSSZ = 40  # ennél rövidebb, melléklet nélküli üzenet nem számít belügynek


def is_belugy_channel(channel: Any) -> bool:
    """Az ország „…-belügyek-és-infok” szobája (a /rp-gm assign hozza létre)."""
    return "belügy" in (getattr(channel, "name", "") or "").lower()


def extract_affair_title(full_text: str) -> str:
    """Kinyeri az első értelmes sort címként."""
    for line in full_text.splitlines():
        cleaned = line.strip().lstrip("#*-•> ").rstrip("*").strip()
        if cleaned:
            return cleaned[:100]
    return "Belpolitikai RP-poszt"


def detect_secret_channel(channel: discord.abc.GuildChannel | discord.Thread | Any) -> bool:
    """Eldönti, hogy a csatorna privát/titkos-e (pl. parancsok-és-kémkedés szoba)."""
    name = getattr(channel, "name", "").lower()
    if any(k in name for k in ("parancs", "titkos", "kem", "kém", "secret", "priv", "spy")):
        return True
    guild = getattr(channel, "guild", None)
    if guild and hasattr(channel, "permissions_for"):
        perms = channel.permissions_for(guild.default_role)
        if not perms.view_channel:
            return True
    return False


def build_affair_preview_embeds(
    affair: InternalAffair,
    country: Country,
    guild_id: Optional[int] = None,
) -> List[discord.Embed]:
    """
    A teljes RP-szöveget 1000 karakteres mezőkre és több Embedre bontja,
    így Discordon belül hiánytalanul olvasható marad.
    """
    secret_badge = "🔒 Titkos belügy" if getattr(affair, "is_secret", False) else "🌐 Publikus belügy"
    jump_url = ""
    if guild_id and getattr(affair, "channel_id", None) and getattr(affair, "message_id", None):
        jump_url = f" • [↗️ Ugrás az eredeti posztra](https://discord.com/channels/{guild_id}/{affair.channel_id}/{affair.message_id})"

    header_embed = discord.Embed(
        title=f"📋 #{affair.id} — {affair.title}",
        description=(
            f"**Ország:** {country.name} (`{country.tag}`) | **Kör:** `#{affair.round_number}`\n"
            f"**Típus:** {secret_badge} | **Státusz:** `{affair.status}`{jump_url}"
        ),
        color=discord.Color.dark_purple() if getattr(affair, "is_secret", False) else discord.Color.gold(),
    )

    body = affair.description or "(Nincs szöveg)"
    slices = [body[i : i + 1000] for i in range(0, len(body), 1000)]
    if not slices:
        slices = ["(Üres)"]

    embeds: List[discord.Embed] = [header_embed]
    current_embed = header_embed
    chars_in_embed = len(header_embed.title or "") + len(header_embed.description or "")

    for idx, chunk in enumerate(slices[:15], start=1):
        field_name = "📜 RP-szöveg" if len(slices) == 1 else f"📜 RP-szöveg ({idx}/{min(len(slices), 15)}. rész)"
        if chars_in_embed + len(chunk) + 40 > 5500 or len(current_embed.fields) >= 5:
            current_embed = discord.Embed(
                title=f"📋 #{affair.id} — Folytatás",
                color=header_embed.color,
            )
            embeds.append(current_embed)
            chars_in_embed = 40
        current_embed.add_field(name=field_name, value=chunk, inline=False)
        chars_in_embed += len(chunk) + len(field_name)

    if len(slices) > 15:
        current_embed.set_footer(text=f"A szöveg ({len(body)} karakter) első 15 000 karaktere látható.")

    return embeds[:5]


def parse_cost_input(raw: str, gdp: float) -> float:
    """
    Értelmezi a GM által megadott költséget:
    - '50000' -> +50000.0 (levonás a kincstárból)
    - '3%' -> gdp * 0.03 (levonás a kincstárból)
    - '-25000' -> -25000.0 (bevétel jóváírása a kincstárba)
    """
    cleaned = (raw or "").strip().replace(" ", "").replace(",", ".")
    if not cleaned:
        return 0.0
    if cleaned.endswith("%"):
        pct = float(cleaned[:-1])
        return gdp * (pct / 100.0)
    return float(cleaned)


# =====================================================================
# JÁTÉKOS BEKÜLDŐ MEGERŐSÍTŐ VIEW (TITKOS / CÍM VÁLTÁS 1 KATTINTÁSSAL)
# =====================================================================

class EditTitleModal(discord.ui.Modal, title="Belügy címének szerkesztése"):
    new_title = discord.ui.TextInput(
        label="Rövid, beszédes cím",
        placeholder="Pl. Vidéki vasútfejlesztési és szociális törvény",
        max_length=100,
        required=True,
    )

    def __init__(self, affair_id: int):
        super().__init__()
        self.affair_id = affair_id

    async def on_submit(self, interaction: discord.Interaction) -> None:
        async with get_session() as session:
            affair = await session.get(InternalAffair, self.affair_id)
            if not affair:
                return await interaction.response.send_message("❌ Az ügy nem található.", ephemeral=True)
            affair.title = str(self.new_title.value).strip()[:100]
            await session.commit()
            await interaction.response.send_message(
                f"✅ Belügy címe frissítve: **{self.new_title.value}**",
                ephemeral=True,
            )


class SubmissionConfirmView(discord.ui.View):
    def __init__(self, affair_id: int, author_id: int, is_secret: bool):
        super().__init__(timeout=300)
        self.affair_id = affair_id
        self.author_id = author_id
        self.is_secret = is_secret
        self._sync_toggle_label()

    def _sync_toggle_label(self) -> None:
        for item in self.children:
            if isinstance(item, discord.ui.Button) and item.custom_id == "toggle_secret":
                item.label = "👁️ Váltás publikusra" if self.is_secret else "🔒 Váltás titkosra"
                item.style = discord.ButtonStyle.secondary if self.is_secret else discord.ButtonStyle.primary

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id and not (is_gm(interaction) or is_admin(interaction)):
            await interaction.response.send_message("❌ Csak a poszt beküldője módosíthatja.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="🔒 Váltás titkosra", style=discord.ButtonStyle.primary, custom_id="toggle_secret")
    async def toggle_secret(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with get_session() as session:
            affair = await session.get(InternalAffair, self.affair_id)
            if not affair:
                return await interaction.response.send_message("❌ Az ügy nem található.", ephemeral=True)
            affair.is_secret = not bool(affair.is_secret)
            self.is_secret = bool(affair.is_secret)
            await session.commit()

        self._sync_toggle_label()
        mode_txt = "🔒 **Titkos belügy** (csak te és a GM-ek látják)" if self.is_secret else "🌐 **Publikus belügy**"
        await interaction.response.edit_message(
            content=f"✅ Belügy rögzítve (`#{self.affair_id}`) — Jelenlegi besorolás: {mode_txt}",
            view=self,
        )

    @discord.ui.button(label="✏️ Cím átírása", style=discord.ButtonStyle.secondary)
    async def edit_title(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(EditTitleModal(self.affair_id))


# =====================================================================
# ADMIN / GM TÖBBHATÁSÚ BÍRÁLÓPANEL
# =====================================================================

class CostAndNotesModal(discord.ui.Modal, title="Költség, építési kapacitás & címke"):
    money_input = discord.ui.TextInput(
        label="Kincstári költség (összeg vagy GDP %)",
        placeholder="0 (pl. 50000, 3%, vagy -25000 bevételhez)",
        required=False,
        max_length=32,
    )
    ek_input = discord.ui.TextInput(
        label="Építési kapacitás (ÉK) terhelés",
        placeholder="0 (pl. 25000 vagy 10% — üresen hagyva 0)",
        required=False,
        max_length=32,
    )
    label_input = discord.ui.TextInput(
        label="Módosító neve / GM megjegyzés (opcionális)",
        placeholder="Üresen hagyva a belügy címét használja",
        required=False,
        max_length=120,
    )

    def __init__(self, parent_view: "MultiEffectGradingView"):
        super().__init__()
        self.parent_view = parent_view
        self.money_input.default = parent_view.raw_money_cost
        self.ek_input.default = parent_view.raw_ek_cost
        self.label_input.default = parent_view.custom_label

    async def on_submit(self, interaction: discord.Interaction) -> None:
        self.parent_view.raw_money_cost = str(self.money_input.value or "").strip()
        self.parent_view.raw_ek_cost = str(self.ek_input.value or "").strip()
        self.parent_view.custom_label = str(self.label_input.value or "").strip()
        await interaction.response.send_message(
            f"✅ Mentve: Költség=`{self.parent_view.raw_money_cost or '0'}` | "
            f"ÉK=`{self.parent_view.raw_ek_cost or '0'}` | "
            f"Címke=`{self.parent_view.custom_label or 'Alapértelmezett'}`",
            ephemeral=True,
        )


class MultiEffectGradingView(discord.ui.View):
    """
    Egyetlen panelen teszi lehetővé több terület együttes módosítását
    0.0–1.0 arányszámokon és módosítókon keresztül, pénz- és ÉK-levonással.
    """

    def __init__(
        self,
        affair_id: int,
        country_id: int,
        target_message: Optional[discord.Message] = None,
    ):
        super().__init__(timeout=600)
        self.affair_id = affair_id
        self.country_id = country_id
        self.target_message = target_message

        self.selected_grade: Optional[int] = None
        self.selected_targets: List[str] = []
        self.duration_rounds: int = 2
        self.raw_money_cost: str = ""
        self.raw_ek_cost: str = ""
        self.custom_label: str = ""

    @discord.ui.select(
        placeholder="1. Sikeresség / osztályzat (+3 .. -3)",
        row=0,
        options=[
            discord.SelectOption(label="+3: Kiemelkedő áttörés", value="3"),
            discord.SelectOption(label="+2: Sikeres végrehajtás", value="2"),
            discord.SelectOption(label="+1: Mérsékelt siker", value="1"),
            discord.SelectOption(label="0: Semleges / csak RP-ízesítés", value="0"),
            discord.SelectOption(label="-1: Kisebb kudarc / ellenállás", value="-1"),
            discord.SelectOption(label="-2: Kudarc", value="-2"),
            discord.SelectOption(label="-3: Súlyos katasztrófa / botrány", value="-3"),
        ],
    )
    async def grade_select(self, interaction: discord.Interaction, select: discord.ui.Select):
        self.selected_grade = int(select.values[0])
        await interaction.response.defer()

    @discord.ui.select(
        placeholder="2. Érintett területek (egyszerre akár 1–6 is kijelölhető!)",
        row=1,
        min_values=1,
        max_values=6,
        options=[
            discord.SelectOption(label="📈 Gazdasági növekedés (GROWTH)", value="economy"),
            discord.SelectOption(label="🏭 Ipari / szektortermelés (SECTOR_BONUS)", value="sector"),
            discord.SelectOption(label="⚖️ Stabilitás (azonnali)", value="stability"),
            discord.SelectOption(label="🕵️ Korrupció (azonnali; + siker csökkenti)", value="corruption"),
            discord.SelectOption(label="🎓 Írástudás és oktatás (azonnali)", value="literacy"),
            discord.SelectOption(label="🛤️ Infrastruktúra szint (azonnali)", value="infrastructure"),
            discord.SelectOption(label="🔬 Kutatás-fejlesztés (TECH_RESEARCH)", value="technology"),
            discord.SelectOption(label="⚔️ Haderő és morál (MILITARY)", value="military"),
            discord.SelectOption(label="🚢 Kereskedelem (TRADE)", value="trade"),
            discord.SelectOption(label="⚡ Politikai erő (PP)", value="pp"),
        ],
    )
    async def target_select(self, interaction: discord.Interaction, select: discord.ui.Select):
        self.selected_targets = list(select.values)
        await interaction.response.defer()

    @discord.ui.select(
        placeholder="3. Módosítók időtartama (alapértelmezett: 2 kör)",
        row=2,
        options=[
            discord.SelectOption(label="⏱️ Rövid távú (2 kör)", value="2", default=True),
            discord.SelectOption(label="⏱️ Középtávú (4 kör)", value="4"),
            discord.SelectOption(label="⏱️ Hosszú távú (6 kör)", value="6"),
            discord.SelectOption(label="♾️ Állandó / végleges módosító", value="0"),
        ],
    )
    async def duration_select(self, interaction: discord.Interaction, select: discord.ui.Select):
        self.duration_rounds = int(select.values[0])
        await interaction.response.defer()

    @discord.ui.button(label="💰 Költség, ÉK & címke", style=discord.ButtonStyle.secondary, row=3)
    async def open_cost_modal(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(CostAndNotesModal(self))

    @discord.ui.button(label="✅ Jóváhagyás és alkalmazás", style=discord.ButtonStyle.success, row=3)
    async def confirm_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.selected_grade is None:
            return await interaction.response.send_message(
                "❌ Előbb válassz osztályzatot (`1. Sikeresség`)!", ephemeral=True
            )
        if not self.selected_targets and self.selected_grade != 0:
            return await interaction.response.send_message(
                "❌ Válassz legalább egy érintett területet (`2. Érintett területek`)!", ephemeral=True
            )

        grade = self.selected_grade
        targets = self.selected_targets or []

        combo_scale = 1.0
        if len(targets) == 3:
            combo_scale = 0.80
        elif len(targets) >= 4:
            combo_scale = 0.65

        async with get_session() as session:
            country = await session.scalar(select(Country).where(Country.id == self.country_id))
            affair = await session.get(InternalAffair, self.affair_id)
            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1

            if not country or not affair:
                return await interaction.response.send_message("❌ Ország vagy belügy nem található.", ephemeral=True)

            gdp = max(100_000.0, float(country.gdp or 1_000_000.0))
            try:
                money_cost = parse_cost_input(self.raw_money_cost, gdp)
                ek_cost = max(0.0, parse_cost_input(self.raw_ek_cost, gdp))
            except ValueError:
                return await interaction.response.send_message(
                    "❌ Hibás számformátum a költség vagy ÉK mezőben (pl. `50000` vagy `3%`).",
                    ephemeral=True,
                )

            current_treasury = float(country.treasury or 0.0)
            sym = country.currency_symbol or "$"
            if money_cost > 0 and current_treasury < money_cost:
                return await interaction.response.send_message(
                    f"❌ Nincs elég fedezet a kincstárban! Szükséges: `{format_currency(money_cost, sym)}`, elérhető: `{format_currency(current_treasury, sym)}`.",
                    ephemeral=True,
                )

            country.treasury = current_treasury - money_cost

            if ek_cost > 0:
                country.construction_used_this_round = round(
                    float(country.construction_used_this_round or 0.0) + ek_cost, 2
                )
                if RoundInvestment is not None:
                    session.add(RoundInvestment(country_id=country.id, round_number=rnd, amount=ek_cost))

            is_secret = bool(getattr(affair, "is_secret", False))
            base_label = (self.custom_label or affair.title or "Belügyi intézkedés")[:70]
            mod_prefix = f"[TITKOS] {base_label}" if is_secret else f"Belügy: {base_label}"
            expires = (rnd + self.duration_rounds) if self.duration_rounds > 0 else None
            dur_txt = f"{self.duration_rounds} körre" if self.duration_rounds > 0 else "véglegesen"

            effect_lines: List[str] = []

            for t in targets:
                if t == "economy":
                    scale = {3: 0.045, 2: 0.030, 1: 0.015, 0: 0.0, -1: -0.015, -2: -0.030, -3: -0.045}
                    val = round(scale[grade] * combo_scale, 4)
                    if val != 0:
                        session.add(
                            Modifier(
                                country_id=country.id,
                                name=mod_prefix,
                                modifier_type="GROWTH",
                                value=val,
                                description=f"RP-belügy (#{affair.id}) gazdasági hatása",
                                applied_round=rnd,
                                expires_round=expires,
                                is_active=True,
                            )
                        )
                    effect_lines.append(f"• 📈 **GDP növekedés:** `{val * 100:+.2f}%` ({dur_txt})")

                elif t == "sector":
                    scale = {3: 0.08, 2: 0.05, 1: 0.025, 0: 0.0, -1: -0.025, -2: -0.05, -3: -0.08}
                    val = round(scale[grade] * combo_scale, 4)
                    if val != 0:
                        session.add(
                            Modifier(
                                country_id=country.id,
                                name=mod_prefix,
                                modifier_type="SECTOR_BONUS",
                                value=val,
                                description=f"RP-belügy (#{affair.id}) ipari/szektor hatása",
                                applied_round=rnd,
                                expires_round=expires,
                                is_active=True,
                            )
                        )
                    effect_lines.append(f"• 🏭 **Szektortermelés:** `{val * 100:+.1f}%` ({dur_txt})")

                elif t == "stability":
                    scale = {3: 0.12, 2: 0.08, 1: 0.04, 0: 0.0, -1: -0.04, -2: -0.08, -3: -0.14}
                    val = round(scale[grade] * combo_scale, 4)
                    country.stability = clamp(float(nz(country.stability, 0.5)) + val, 0.0, 1.0)
                    effect_lines.append(
                        f"• ⚖️ **Stabilitás:** `{val * 100:+.1f}%` (új: `{country.stability * 100:.1f}%`)"
                    )

                elif t == "corruption":
                    scale = {3: -0.08, 2: -0.05, 1: -0.025, 0: 0.0, -1: 0.02, -2: 0.05, -3: 0.08}
                    val = round(scale[grade] * combo_scale, 4)
                    country.corruption = clamp(float(nz(country.corruption, 0.3)) + val, 0.0, 1.0)
                    effect_lines.append(
                        f"• 🕵️ **Korrupció:** `{val * 100:+.1f}%` (új: `{country.corruption * 100:.1f}%`)"
                    )

                elif t == "literacy":
                    scale = {3: 0.05, 2: 0.03, 1: 0.015, 0: 0.0, -1: -0.01, -2: -0.02, -3: -0.04}
                    val = round(scale[grade] * combo_scale, 4)
                    country.literacy_rate = clamp(float(country.literacy_rate or 0.5) + val, 0.0, 1.0)
                    effect_lines.append(
                        f"• 🎓 **Írástudás:** `{val * 100:+.1f}%` (új: `{country.literacy_rate * 100:.1f}%`)"
                    )

                elif t == "infrastructure":
                    scale = {3: 0.60, 2: 0.35, 1: 0.15, 0: 0.0, -1: -0.15, -2: -0.35, -3: -0.60}
                    val = round(scale[grade] * combo_scale, 3)
                    country.infrastructure_level = clamp(
                        float(country.infrastructure_level or 3.0) + val, 0.5, 10.0
                    )
                    effect_lines.append(
                        f"• 🛤️ **Infrastruktúra:** `{val:+.2f}` (új: `{country.infrastructure_level:.2f}/10`)"
                    )

                elif t == "technology":
                    scale = {3: 0.12, 2: 0.08, 1: 0.04, 0: 0.0, -1: -0.04, -2: -0.08, -3: -0.12}
                    val = round(scale[grade] * combo_scale, 4)
                    if val != 0:
                        session.add(
                            Modifier(
                                country_id=country.id,
                                name=mod_prefix,
                                modifier_type="TECH_RESEARCH",
                                value=val,
                                description=f"RP-belügy (#{affair.id}) tudományos hatása",
                                applied_round=rnd,
                                expires_round=expires,
                                is_active=True,
                            )
                        )
                    effect_lines.append(f"• 🔬 **Kutatási sebesség:** `{val * 100:+.1f}%` ({dur_txt})")

                elif t == "military":
                    scale = {3: 0.10, 2: 0.06, 1: 0.03, 0: 0.0, -1: -0.03, -2: -0.06, -3: -0.10}
                    val = round(scale[grade] * combo_scale, 4)
                    if val != 0:
                        session.add(
                            Modifier(
                                country_id=country.id,
                                name=mod_prefix,
                                modifier_type="MILITARY",
                                value=val,
                                description=f"RP-belügy (#{affair.id}) katonai/morál hatása",
                                applied_round=rnd,
                                expires_round=expires,
                                is_active=True,
                            )
                        )
                    effect_lines.append(f"• ⚔️ **Haderő / harci morál:** `{val * 100:+.1f}%` ({dur_txt})")

                elif t == "trade":
                    scale = {3: 0.10, 2: 0.06, 1: 0.03, 0: 0.0, -1: -0.03, -2: -0.06, -3: -0.10}
                    val = round(scale[grade] * combo_scale, 4)
                    if val != 0:
                        session.add(
                            Modifier(
                                country_id=country.id,
                                name=mod_prefix,
                                modifier_type="TRADE",
                                value=val,
                                description=f"RP-belügy (#{affair.id}) kereskedelmi hatása",
                                applied_round=rnd,
                                expires_round=expires,
                                is_active=True,
                            )
                        )
                    effect_lines.append(f"• 🚢 **Kereskedelmi bevétel:** `{val * 100:+.1f}%` ({dur_txt})")

                elif t == "pp":
                    scale = {3: 30.0, 2: 20.0, 1: 10.0, 0: 0.0, -1: -10.0, -2: -20.0, -3: -30.0}
                    val = round(scale[grade] * combo_scale, 1)
                    prof = await get_or_create_political_profile(session, country.id)
                    prof.political_power = clamp((prof.political_power or 50.0) + val, 0.0, 200.0)
                    effect_lines.append(
                        f"• ⚡ **Politikai erő (PP):** `{val:+.1f} PP` (új: `{prof.political_power:.1f} PP`)"
                    )

            if not effect_lines:
                effect_lines.append("• 📜 Narratív RP-esemény (számszerű módosító nélkül).")

            summary_text = "\n".join(effect_lines)
            affair.status = "approved"
            affair.reviewed_at = datetime.datetime.utcnow()
            affair.gm_notes = (
                f"Bírálta: {interaction.user.display_name} | Osztályzat: {grade:+} | "
                f"Költség: {money_cost:,.0f} | ÉK: {ek_cost:,.0f}"
            )

            if not is_secret:
                session.add(
                    RoundLog(
                        round_number=rnd,
                        country_id=country.id,
                        event_type="INTERNAL_AFFAIR",
                        description=f"Belügy elbírálva ({affair.title}): {grade:+}",
                    )
                )

            await session.commit()

            embed = discord.Embed(
                title=f"{'🔒 [TITKOS] ' if is_secret else '🏛️ '}Belügyi határozat — {country.name} ({country.tag})",
                description=f"**Ügy:** #{affair.id} — *{affair.title}*",
                color=discord.Color.green() if grade > 0 else (discord.Color.red() if grade < 0 else discord.Color.gold()),
            )
            embed.add_field(name="📊 Eredmény", value=f"`{grade:+}`", inline=True)
            if money_cost > 0:
                embed.add_field(name="💰 Kincstári költség", value=f"`-{format_currency(money_cost, sym)}`", inline=True)
            elif money_cost < 0:
                embed.add_field(name="💰 Kincstári bevétel", value=f"`+{format_currency(abs(money_cost), sym)}`", inline=True)
            if ek_cost > 0:
                embed.add_field(name="🏗️ Építési kapacitás", value=f"`-{format_currency(ek_cost, sym)}`", inline=True)

            embed.add_field(name="⚙️ Alkalmazott hatások", value=summary_text, inline=False)
            embed.set_footer(text=f"Elbírálta: {interaction.user.display_name}")

            sent_to_channel = False
            if self.target_message is not None:
                try:
                    await self.target_message.reply(embed=embed)
                    sent_to_channel = True
                except discord.HTTPException:
                    pass

            if not sent_to_channel and getattr(affair, "channel_id", None):
                ch = interaction.client.get_channel(int(affair.channel_id))
                if ch is None:
                    try:
                        ch = await interaction.client.fetch_channel(int(affair.channel_id))
                    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                        ch = None
                if isinstance(ch, discord.abc.Messageable):
                    try:
                        await ch.send(embed=embed)
                    except discord.HTTPException:
                        pass

            await send_audit_log(
                interaction.client,
                f"📝 Belügy elbírálva: {country.name} ({country.tag}) {'🔒' if is_secret else ''}",
                f"**Ügy:** `#{affair.id}` — {affair.title}\n**GM:** {interaction.user.mention}\n"
                f"**Osztályzat:** `{grade:+}` | **Költség:** `{format_currency(money_cost, sym)}` | **ÉK:** `{format_currency(ek_cost, sym)}`\n"
                f"{summary_text}",
                discord.Color.gold(),
            )

            await interaction.response.send_message(
                f"✅ **#{self.affair_id}** belügy elbírálva, a hatások érvénybe léptek.", ephemeral=True
            )
            self.stop()

    @discord.ui.button(label="❌ Elutasítás", style=discord.ButtonStyle.danger, row=3)
    async def reject_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with get_session() as session:
            affair = await session.get(InternalAffair, self.affair_id)
            country = await session.scalar(select(Country).where(Country.id == self.country_id))
            if not affair:
                return await interaction.response.send_message("❌ Az ügy nem található.", ephemeral=True)
            affair.status = "rejected"
            affair.reviewed_at = datetime.datetime.utcnow()
            affair.gm_notes = f"Elutasította: {interaction.user.display_name}"
            await session.commit()

            if self.target_message is not None:
                try:
                    await self.target_message.reply(
                        f"❌ **Belügyi javaslat elutasítva / érvénytelenítve** (`#{affair.id}` — *{affair.title}*)."
                    )
                except discord.HTTPException:
                    pass

            if country:
                await send_audit_log(
                    interaction.client,
                    f"🚫 Belügy elutasítva: {country.name} ({country.tag})",
                    f"**Ügy:** `#{affair.id}` — {affair.title}\n**GM:** {interaction.user.mention}",
                    discord.Color.red(),
                )

            await interaction.response.send_message(f"🚫 **#{self.affair_id}** belügy elutasítva.", ephemeral=True)
            self.stop()


class PendingAffairSelect(discord.ui.Select):
    def __init__(self, items: List[tuple[InternalAffair, Country]]):
        options = []
        for affair, country in items[:25]:
            prefix = "🔒" if getattr(affair, "is_secret", False) else "🌐"
            label = f"{prefix} #{affair.id} [{country.tag}] {affair.title}"[:100]
            desc = f"Kör #{affair.round_number} • {len(affair.description or '')} karakter"[:100]
            options.append(discord.SelectOption(label=label, value=str(affair.id), description=desc))
        super().__init__(placeholder="Válassz ki egy függő belügyet a bírálathoz...", options=options)

    async def callback(self, interaction: discord.Interaction):
        affair_id = int(self.values[0])
        async with get_session() as session:
            affair = await session.get(InternalAffair, affair_id)
            if not affair:
                return await interaction.response.send_message("❌ Az ügy már nem található.", ephemeral=True)
            country = await session.scalar(select(Country).where(Country.id == affair.country_id))
            if not country:
                return await interaction.response.send_message("❌ Ország nem található.", ephemeral=True)

            embeds = build_affair_preview_embeds(affair, country, interaction.guild_id)
            view = MultiEffectGradingView(affair_id=affair.id, country_id=country.id, target_message=None)
            await interaction.response.send_message(embeds=embeds, view=view, ephemeral=True)


class PendingQueueView(discord.ui.View):
    def __init__(self, items: List[tuple[InternalAffair, Country]]):
        super().__init__(timeout=300)
        self.add_item(PendingAffairSelect(items))


# =====================================================================
# JOBBKLIKKES KONTEXTUSMENÜK (JÁTÉKOS BEKÜLDÉS + GM ÉRTÉKELÉS)
# =====================================================================

class InternalAffairsCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.submit_ctx_menu = app_commands.ContextMenu(
            name="Belugy bekuldese",
            callback=self.submit_affair_context,
        )
        self.grade_ctx_menu = app_commands.ContextMenu(
            name="RP Ertekeles",
            callback=self.grade_affair_context,
        )
        self.bot.tree.add_command(self.submit_ctx_menu)
        self.bot.tree.add_command(self.grade_ctx_menu)

    async def cog_load(self) -> None:
        await ensure_internal_affairs_schema()

    async def cog_unload(self) -> None:
        self.bot.tree.remove_command(self.submit_ctx_menu.name, type=self.submit_ctx_menu.type)
        self.bot.tree.remove_command(self.grade_ctx_menu.name, type=self.grade_ctx_menu.type)

    # -----------------------------------------------------------------
    # Automatikus beküldés: a belügy-szobába írt minden üzenet egy belügy
    # -----------------------------------------------------------------
    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or not message.guild or not is_belugy_channel(message.channel):
            return
        tartalom = (message.content or "").strip()
        if len(tartalom) < MIN_BELUGY_HOSSZ and not message.attachments:
            return  # rövid megjegyzés („ok”, „köszi”), nem RP-poszt
        async with get_session() as session:
            country = await session.scalar(select(Country).where(Country.discord_user_id == message.author.id))
            if not country:
                return  # GM vagy ország nélküli tag írt a szobába
            if await session.scalar(select(InternalAffair.id).where(InternalAffair.message_id == message.id)):
                return
            full_text = tartalom or "(Melléklet / beágyazott tartalom)"
            title = extract_affair_title(full_text)
            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1
            affair = InternalAffair(
                country_id=country.id, round_number=rnd, title=title, description=full_text,
                status="pending", channel_id=message.channel.id, message_id=message.id, is_secret=False,
            )
            session.add(affair)
            await session.commit()
            await session.refresh(affair)
            affair_id, c_name, c_tag = affair.id, country.name, country.tag

        try:
            await message.add_reaction("📨")  # jelzés a játékosnak: beérkezett, bírálatra vár
        except discord.HTTPException:
            pass
        await send_audit_log(
            self.bot,
            f"📨 Új belügy vár bírálatra: {c_name} ({c_tag})",
            f"**Ügy:** `#{affair_id}` — **{title}**\n"
            f"**Játékos:** {message.author.mention} | **Kör:** `#{rnd}` | **Hossz:** `{len(full_text)}` karakter\n"
            f"**Link:** [↗️ Ugrás a posztra]({message.jump_url})\n\n"
            f"{full_text[:600]}{'...' if len(full_text) > 600 else ''}",
            discord.Color.blue(),
        )

    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload: discord.RawMessageUpdateEvent) -> None:
        """Ha a játékos javítja a még el nem bírált posztját, a belügy szövege is frissül."""
        tartalom = (payload.data.get("content") or "").strip()
        if not tartalom:
            return
        async with get_session() as session:
            affair = await session.scalar(select(InternalAffair).where(InternalAffair.message_id == payload.message_id))
            if affair and affair.status == "pending":
                affair.description = tartalom
                affair.title = extract_affair_title(tartalom)
                await session.commit()

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent) -> None:
        """A törölt, még el nem bírált poszt kikerül a GM várólistájáról."""
        async with get_session() as session:
            affair = await session.scalar(select(InternalAffair).where(InternalAffair.message_id == payload.message_id))
            if affair and affair.status == "pending":
                await session.delete(affair)
                await session.commit()

    async def submit_affair_context(self, interaction: discord.Interaction, message: discord.Message):
        is_staff = is_gm(interaction) or is_admin(interaction)
        if message.author.id != interaction.user.id and not is_staff:
            return await interaction.response.send_message(
                "❌ Csak a saját RP-üzenetedet küldheted be belügyként!", ephemeral=True
            )

        await interaction.response.defer(ephemeral=True)
        async with get_session() as session:
            country = await session.scalar(
                select(Country).where(Country.discord_user_id == message.author.id)
            )
            if not country:
                return await interaction.followup.send(
                    "❌ Az üzenet szerzőjéhez nincs ország rendelve.", ephemeral=True
                )

            existing = await session.scalar(
                select(InternalAffair).where(InternalAffair.message_id == message.id)
            )
            if existing:
                return await interaction.followup.send(
                    f"ℹ️ Ez a poszt már be van küldve (`#{existing.id}` — **{existing.title}**, státusz: `{existing.status}`).",
                    ephemeral=True,
                )

            if is_belugy_channel(message.channel):  # ott egy üzenet = egy belügy, nincs összefűzés
                full_text, msg_count = (message.content or "").strip() or "(Melléklet / beágyazott tartalom)", 1
            else:
                full_text, msg_count = await stitch_rp_messages(message)
            title = extract_affair_title(full_text)
            is_secret = detect_secret_channel(message.channel)

            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1

            affair = InternalAffair(
                country_id=country.id,
                round_number=rnd,
                title=title,
                description=full_text,
                status="pending",
                channel_id=message.channel.id,
                message_id=message.id,
                is_secret=is_secret,
            )
            session.add(affair)
            await session.commit()
            await session.refresh(affair)

            jump_url = f"https://discord.com/channels/{interaction.guild_id}/{message.channel.id}/{message.id}"
            mode_label = "🔒 **Titkos belügy** (privát szobából észlelve)" if is_secret else "🌐 **Publikus belügy**"

            await send_audit_log(
                self.bot,
                f"{'🔒' if is_secret else '📨'} Új belügy vár bírálatra: {country.name} ({country.tag})",
                f"**Ügy:** `#{affair.id}` — **{title}**\n"
                f"**Játékos:** {message.author.mention} | **Kör:** `#{rnd}` | **Hossz:** `{len(full_text)}` karakter (`{msg_count}` üzenet)\n"
                f"**Link:** [↗️ Ugrás a posztra]({jump_url})\n\n"
                f"{full_text[:600]}{'...' if len(full_text) > 600 else ''}",
                discord.Color.dark_purple() if is_secret else discord.Color.blue(),
            )

            view = SubmissionConfirmView(affair_id=affair.id, author_id=message.author.id, is_secret=is_secret)
            await interaction.followup.send(
                f"✅ **Belügy beküldve GM-bírálatra** (`#{affair.id}`)\n"
                f"• **Cím:** {title}\n"
                f"• **Besorolás:** {mode_label}\n"
                f"• **Összefűzött terjedelem:** `{msg_count}` üzenet (`{len(full_text)}` karakter)",
                view=view,
                ephemeral=True,
            )

    async def grade_affair_context(self, interaction: discord.Interaction, message: discord.Message):
        if not (is_gm(interaction) or is_admin(interaction)):
            return await interaction.response.send_message(
                "❌ Nincs jogosultságod a belügyek elbírálásához.", ephemeral=True
            )

        await interaction.response.defer(ephemeral=True)
        async with get_session() as session:
            country = await session.scalar(
                select(Country).where(Country.discord_user_id == message.author.id)
            )
            if not country:
                return await interaction.followup.send(
                    "❌ Az üzenet szerzőjéhez nincs ország rendelve.", ephemeral=True
                )

            affair = await session.scalar(
                select(InternalAffair).where(InternalAffair.message_id == message.id)
            )
            if not affair:
                full_text, _ = await stitch_rp_messages(message)
                gs = await session.scalar(select(GameState).limit(1))
                rnd = gs.current_round if gs else 1
                affair = InternalAffair(
                    country_id=country.id,
                    round_number=rnd,
                    title=extract_affair_title(full_text),
                    description=full_text,
                    status="pending",
                    channel_id=message.channel.id,
                    message_id=message.id,
                    is_secret=detect_secret_channel(message.channel),
                )
                session.add(affair)
                await session.commit()
                await session.refresh(affair)

            embeds = build_affair_preview_embeds(affair, country, interaction.guild_id)
            view = MultiEffectGradingView(
                affair_id=affair.id,
                country_id=country.id,
                target_message=message,
            )
            await interaction.followup.send(embeds=embeds, view=view, ephemeral=True)


# =====================================================================
# JÁTÉKOS ÉS GM BELPOLITIKA PARANCSCSOPORT (/belpolitika)
# =====================================================================

class PoliticsCog(
    commands.GroupCog,
    group_name="belpolitika",
    description="Belpolitika, államforma, politikai erő (PP), RP-ügyek és vészhelyzeti rendeletek",
):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="info", description="Ország belpolitikai helyzete, ideológiája és politikai ereje (PP)")
    @app_commands.autocomplete(country_tag=country_autocomplete)
    async def info(self, interaction: discord.Interaction, country_tag: str | None = None):
        async with get_session() as session:
            if country_tag:
                country = await session.scalar(select(Country).where(Country.tag == country_tag.upper()))
            else:
                country = await session.scalar(select(Country).where(Country.discord_user_id == interaction.user.id))
            if not country:
                return await interaction.response.send_message("❌ Ország nem található.", ephemeral=True)

            prof = await get_or_create_political_profile(session, country.id)
            await session.commit()

            gov_key = (country.government_type or "democracy").lower()
            if gov_key == "monarchy":
                gov_key = "authoritarian"
            cfg = IDEOLOGY_CONFIG.get(gov_key, IDEOLOGY_CONFIG["democracy"])

            stab = float(nz(country.stability, 0.5))
            corr = float(nz(country.corruption, 0.3))
            lit = float(country.literacy_rate or 0.5)
            opp = float(prof.opposition_strength or 0.2)
            pp_gain = clamp(10.0 + (stab * 12.0) + (lit * 5.0) - (corr * 8.0) - (opp * 4.0), 3.0, 28.0)

            embed = discord.Embed(
                title=f"🏛️ Belpolitikai áttekintés: {country.name} ({country.tag})",
                description=f"**Államforma / ideológia:** {cfg['label']}\n*{cfg['desc']}*",
                color=discord.Color.dark_gold(),
            )
            embed.add_field(
                name="⚡ Politikai erő (PP)",
                value=f"**`{prof.political_power:.1f} / 200`** *(+{pp_gain:.1f}/kör)*",
                inline=True,
            )
            embed.add_field(name="👑 Kormányzó erő", value=prof.ruling_party or "Nemzeti Kormány", inline=True)
            embed.add_field(name="📊 Stabilitás", value=f"**`{stab * 100:.1f}%`**", inline=True)
            embed.add_field(name="🕵️ Korrupció", value=f"**`{corr * 100:.1f}%`**", inline=True)
            embed.add_field(name="✊ Belső ellenzék", value=f"**`{opp * 100:.0f}%`**", inline=True)
            embed.add_field(name="🎓 Írástudás", value=f"**`{lit * 100:.1f}%`**", inline=True)
            embed.set_footer(text="Tipp: a belügyek-és-infok szobádba írt minden poszt magától belügy lesz.")
            await interaction.response.send_message(embed=embed)

    @app_commands.command(name="reform", description="Államforma és ideológia megváltoztatása (80 PP + 8% stabilitásvesztés)")
    @app_commands.choices(
        ideologia=[
            app_commands.Choice(name="🏛️ Parlamentáris demokrácia (+5% kutatás, +3% kereskedelem)", value="democracy"),
            app_commands.Choice(name="🦅 Totalitárius nacionalizmus / fasizmus (+10% Haderő, +2% Növekedés)", value="fascism"),
            app_commands.Choice(name="☭ Kommunizmus / tanácsrendszer (+8% ipar, +3% infrastruktúra, -5% kereskedelem)", value="communism"),
            app_commands.Choice(name="👑 Autoriter kormányzás / monarchia (+5% Stabilitás, +3% Adóhatékonyság)", value="authoritarian"),
        ]
    )
    async def reform(
        self,
        interaction: discord.Interaction,
        ideologia: app_commands.Choice[str],
        kormanyzo_part: str | None = None,
    ):
        async with get_session() as session:
            country = await session.scalar(select(Country).where(Country.discord_user_id == interaction.user.id))
            if not country:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            prof = await get_or_create_political_profile(session, country.id)
            if (prof.political_power or 0.0) < 80.0:
                return await interaction.response.send_message(
                    f"❌ Az államforma-váltáshoz legalább **`80 PP`** szükséges (jelenlegi: `{prof.political_power:.1f} PP`).",
                    ephemeral=True,
                )

            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1

            prof.political_power -= 80.0
            if kormanyzo_part:
                prof.ruling_party = kormanyzo_part[:80]
            country.government_type = ideologia.value
            country.ideology = None  # a térkép panelje innentől az új rendszert mutatja
            country.stability = clamp((nz(country.stability, 0.5)) - 0.08, 0.0, 1.0)

            await sync_ideology_modifiers(session, country, rnd)
            session.add(
                RoundLog(
                    round_number=rnd,
                    country_id=country.id,
                    event_type="REGIME_CHANGE",
                    description=f"Államforma-váltás: {ideologia.name.split(' (')[0]}",
                )
            )
            await session.commit()

            await send_audit_log(
                self.bot,
                f"🏛️ Államforma-váltás: {country.name} ({country.tag})",
                f"Új rendszer: {ideologia.name.split(' (')[0]}\nKormányzó erő: {prof.ruling_party}",
                discord.Color.orange(),
            )
            await interaction.response.send_message(
                f"🏛️ Államforma-váltás: **{country.name} ({country.tag})** új berendezkedése: **{ideologia.name.split(' (')[0]}**.\n"
                f"• Átmeneti stabilitáscsökkenés: `-8.0%` (jelenlegi stabilitás: `{country.stability * 100:.1f}%`)."
            )

    @app_commands.command(
        name="veszrendelet",
        description="Csak válsághelyzetben: szükségállapoti vészrendelet (utána 4 körig nem adható ki újra)",
    )
    @app_commands.choices(
        tipus=[
            app_commands.Choice(name="🚨 Statárium (55 PP | +8% stab, DE -2% GDP növekedés)", value="martial_law"),
            app_commands.Choice(name="⚖️ Rendkívüli törvényszék (50 PP | -7% korrupció, DE -3% stab)", value="anti_corruption_tribunal"),
            app_commands.Choice(name="🍞 Rendkívüli élelmiszer- és segélyosztás (45 PP + GDP 4% | +6.5% stab)", value="crisis_relief"),
        ]
    )
    async def emergency_decree(self, interaction: discord.Interaction, tipus: app_commands.Choice[str]):
        cfg = EMERGENCY_DECREES[tipus.value]
        async with get_session() as session:
            country = await session.scalar(select(Country).where(Country.discord_user_id == interaction.user.id))
            if not country:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            stab = float(nz(country.stability, 0.5))
            corr = float(nz(country.corruption, 0.3))

            if stab >= 0.35 and corr <= 0.65:
                return await interaction.response.send_message(
                    "❌ **Az országod nem áll szükségállapotban!**\n"
                    f"Vészrendelet kizárólag súlyos válságban (`stabilitás < 35%` vagy `korrupció > 65%`) hirdethető ki "
                    f"(jelenlegi stabilitás: `{stab * 100:.1f}%`, korrupció: `{corr * 100:.1f}%`).\n"
                    "💡 Normál kormányzáshoz írj belpolitikai RP-posztot a belügyek-és-infok szobádba, az magától belügy lesz.",
                    ephemeral=True,
                )

            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1
            prof = await get_or_create_political_profile(session, country.id)

            last_em = int(getattr(prof, "last_emergency_round", -10) or -10)
            if (rnd - last_em) < 4:
                rem = 4 - (rnd - last_em)
                return await interaction.response.send_message(
                    f"❌ Újabb vészrendeletet csak **`{rem}` kör múlva** adhatsz ki.",
                    ephemeral=True,
                )

            if (prof.political_power or 0.0) < cfg["pp_cost"]:
                return await interaction.response.send_message(
                    f"❌ Nincs elég politikai erőd! Szükséges: **`{cfg['pp_cost']:.0f} PP`**, elérhető: **`{prof.political_power:.1f} PP`**.",
                    ephemeral=True,
                )

            money_cost = max(1000.0, float(country.gdp or 100_000.0) * cfg["treasury_ratio"])
            sym = country.currency_symbol or "$"
            if float(country.treasury or 0.0) < money_cost:
                return await interaction.response.send_message(
                    f"❌ Nincs elég fedezet a kincstárban! Szükséges: **`{format_currency(money_cost, sym)}`**.",
                    ephemeral=True,
                )

            prof.political_power -= cfg["pp_cost"]
            prof.last_emergency_round = rnd
            country.treasury -= money_cost

            code = tipus.value
            if code == "martial_law":
                country.stability = clamp(stab + 0.08, 0.0, 1.0)
                prof.opposition_strength = clamp((prof.opposition_strength or 0.2) - 0.06, 0.0, 1.0)
                session.add(
                    Modifier(
                        country_id=country.id,
                        name="Statárium gazdasági terhe",
                        modifier_type="GROWTH",
                        value=-0.02,
                        description="Szükségállapoti kijárási tilalom és termeléskiesés",
                        applied_round=rnd,
                        expires_round=rnd + 2,
                        is_active=True,
                    )
                )
            elif code == "anti_corruption_tribunal":
                country.corruption = clamp(corr - 0.07, 0.0, 1.0)
                country.stability = clamp(stab - 0.03, 0.0, 1.0)
            elif code == "crisis_relief":
                country.stability = clamp(stab + 0.065, 0.0, 1.0)

            session.add(
                RoundLog(
                    round_number=rnd,
                    country_id=country.id,
                    event_type="EMERGENCY_DECREE",
                    description=f"Vészrendelet: {cfg['name']} ({cfg['effect_desc']})",
                )
            )
            await session.commit()

            embed = discord.Embed(
                title=f"🚨 Szükségállapoti vészrendelet — {country.name} ({country.tag})",
                description=(
                    f"**Intézkedés:** {cfg['name']}\n"
                    f"**Hatás:** {cfg['effect_desc']}\n"
                    f"**Költség:** `{cfg['pp_cost']:.0f} PP` és `{format_currency(money_cost, sym)}`\n"
                    f"**Következő vészrendelet:** `4` kör múlva"
                ),
                color=discord.Color.dark_red(),
            )
            await interaction.response.send_message(embed=embed)

    @app_commands.command(name="rp_lista", description="Ország belügyi RP-posztjainak és bírálatainak megtekintése")
    @app_commands.autocomplete(country_tag=country_autocomplete)
    async def rp_lista(self, interaction: discord.Interaction, country_tag: str | None = None):
        await interaction.response.defer(ephemeral=True)
        async with get_session() as session:
            if country_tag:
                country = await session.scalar(select(Country).where(Country.tag == country_tag.upper()))
            else:
                country = await session.scalar(select(Country).where(Country.discord_user_id == interaction.user.id))
            if not country:
                return await interaction.followup.send("❌ Ország nem található.", ephemeral=True)

            is_owner = country.discord_user_id == interaction.user.id
            is_staff = is_gm(interaction) or is_admin(interaction)

            stmt = (
                select(InternalAffair)
                .where(InternalAffair.country_id == country.id)
                .order_by(InternalAffair.id.desc())
                .limit(10)
            )
            affairs = (await session.execute(stmt)).scalars().all()

            embed = discord.Embed(
                title=f"📋 Belügyi nyilvántartás: {country.name} ({country.tag})",
                color=discord.Color.purple(),
            )
            visible_count = 0
            for a in affairs:
                secret = bool(getattr(a, "is_secret", False))
                if secret and not (is_owner or is_staff):
                    continue
                visible_count += 1
                badge = "🔒 " if secret else ""
                notes = f"\n*GM: {a.gm_notes}*" if a.gm_notes else ""
                embed.add_field(
                    name=f"{badge}#{a.id} — {a.title} [`{a.status}`] (Kör #{a.round_number})",
                    value=f"{(a.description or '')[:180]}...{notes}"[:1024],
                    inline=False,
                )

            if visible_count == 0:
                embed.description = "Nincs megjeleníthető belügyi bejegyzés."

            await interaction.followup.send(embed=embed, ephemeral=True)

    @app_commands.command(name="varolista", description="[GM] Elbírálásra váró publikus és titkos belügyek listája")
    @gm_only()
    async def varolista(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        async with get_session() as session:
            rows = (
                await session.execute(
                    select(InternalAffair, Country)
                    .join(Country, Country.id == InternalAffair.country_id)
                    .where(InternalAffair.status == "pending")
                    .order_by(InternalAffair.id.asc())
                    .limit(25)
                )
            ).all()

            if not rows:
                return await interaction.followup.send(
                    "✅ Minden belügy el van bírálva.", ephemeral=True
                )

            lines = []
            for affair, country in rows:
                prefix = "🔒" if getattr(affair, "is_secret", False) else "🌐"
                jump = ""
                if interaction.guild_id and getattr(affair, "channel_id", None) and getattr(affair, "message_id", None):
                    jump = f" ([↗️](https://discord.com/channels/{interaction.guild_id}/{affair.channel_id}/{affair.message_id}))"
                lines.append(
                    f"{prefix} **`#{affair.id}`** • **{country.name} (`{country.tag}`)** — {affair.title} *(Kör #{affair.round_number})*{jump}"
                )

            embed = discord.Embed(
                title=f"📥 Belügyi bírálati várólista ({len(rows)} függő ügy)",
                description="\n".join(lines)[:4000],
                color=discord.Color.gold(),
            )
            embed.set_footer(text="Az alsó menüben válaszd ki az ügyet: megjelenik a teljes szöveg, és ott el is bírálhatod.")
            await interaction.followup.send(embed=embed, view=PendingQueueView(rows), ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(InternalAffairsCog(bot))
    await bot.add_cog(PoliticsCog(bot))