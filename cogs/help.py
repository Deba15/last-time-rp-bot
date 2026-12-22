import discord
from discord import app_commands
from discord.ext import commands
from utils.permissions import is_gm, is_admin


CATEGORY_CONFIG = [
    {
        "key": "start",
        "label": "📘 Gyors kezdés & irányítópult",
        "title": "📘 Gyors kezdés",
        "color": discord.Color.blue(),
        "roots": [],
    },
    {
        "key": "country",
        "label": "🌍 Ország & ranglisták",
        "title": "🌍 Országadatok, demográfia és ranglisták",
        "color": discord.Color.green(),
        "roots": ["attekintes", "orszag", "ranglista", "world_overview"],
    },
    {
        "key": "economy",
        "label": "💰 Gazdaság & beruházás",
        "title": "💰 Gazdaság, költségvetés, szektorok és infláció",
        "color": discord.Color.gold(),
        "roots": ["gazdasag", "economy"],
    },
    {
        "key": "trade_diplo",
        "label": "🤝 Diplomácia & kereskedelem",
        "title": "🤝 Diplomácia, szerződések, gyarmatok és kereskedelem",
        "color": discord.Color.teal(),
        "roots": ["diplomacia", "diplomacy", "kereskedelem", "trade", "alattvalo"],
    },
    {
        "key": "politics",
        "label": "🏛️ Belpolitika & RP",
        "title": "🏛️ Belpolitika, választások és RP-ügyek",
        "color": discord.Color.dark_gold(),
        "roots": ["belpolitika", "valasztas"],
    },
    {
        "key": "military",
        "label": "⚔️ Hadsereg, háború & kutatás",
        "title": "⚔️ Haderő, hadműveletek és kutatás-fejlesztés",
        "color": discord.Color.dark_red(),
        "roots": ["hadsereg", "military", "hadseregcsoport", "haboru", "war", "kutatas", "research"],
    },
    {
        "key": "org_intel",
        "label": "🌐 Szervezetek & hírszerzés",
        "title": "🌐 Nemzetközi szervezetek és hírszerzés",
        "color": discord.Color.purple(),
        "roots": ["nepszovetseg", "szervezet", "hirszerzes", "intel"],
    },
    {
        "key": "round",
        "label": "⏳ Körök & idővonal",
        "title": "⏳ Körök, játékidő és eseménynapló",
        "color": discord.Color.blurple(),
        "roots": ["kor", "round"],
    },
]


def _get_tree_commands(bot: commands.Bot) -> list[app_commands.Command]:
    tree = getattr(bot, "tree", None)
    if not tree or not hasattr(tree, "walk_commands"):
        return []
    return [cmd for cmd in tree.walk_commands() if isinstance(cmd, app_commands.Command)]


def _get_context_menus(bot: commands.Bot) -> list[app_commands.ContextMenu]:
    tree = getattr(bot, "tree", None)
    if not tree or not hasattr(tree, "get_commands"):
        return []
    try:
        return [
            cmd
            for cmd in tree.get_commands(type=discord.AppCommandType.message)
            if isinstance(cmd, app_commands.ContextMenu)
        ]
    except Exception:
        return []


def _is_admin_or_gm_command(cmd: app_commands.Command) -> bool:
    root = cmd.root_parent.name if cmd.root_parent else cmd.name
    checks_str = " ".join(getattr(c, "__qualname__", "") for c in getattr(cmd, "checks", []))
    return (
        root in ("gm", "admin", "rp-gm", "rp-admin", "konyvelo")
        or cmd.name
        in (
            "admin_sugo",
            "admin_help",
            "close",
            "zaras",
            "set_tempo",
            "transfer_state",
            "battle_sim",
            "apply_casualties",
            "set_treaty",
            "impose_reparations",
        )
        or "gm_only" in checks_str
        or "admin_only" in checks_str
    )


def _find_command_hint(cmds: list[app_commands.Command], candidates: list[str], fallback: str) -> str:
    by_name = {c.qualified_name: c for c in cmds}
    for cand in candidates:
        if cand in by_name:
            return f"`/{cand}`"
    for c in cmds:
        root = c.root_parent.name if c.root_parent else c.name
        if root in candidates:
            return f"`/{root}`"
    return f"`/{fallback}`"


def build_category_embed(bot: commands.Bot, key: str) -> discord.Embed:
    if key == "gm_admin":
        return build_gm_admin_help_embed(bot)

    cfg = next((c for c in CATEGORY_CONFIG if c["key"] == key), CATEGORY_CONFIG[0])
    cmds = _get_tree_commands(bot)

    if key == "start":
        dash_cmd = _find_command_hint(cmds, ["attekintes", "orszag info"], "attekintes")
        eco_cmd = _find_command_hint(cmds, ["economy sectors", "economy", "gazdasag"], "economy")
        pol_cmd = _find_command_hint(cmds, ["belpolitika info", "belpolitika"], "belpolitika")
        mil_cmd = _find_command_hint(cmds, ["military status", "military", "hadsereg"], "military")
        res_cmd = _find_command_hint(cmds, ["research status", "research", "kutatas"], "research")
        trd_cmd = _find_command_hint(cmds, ["trade merleg", "trade", "kereskedelem"], "trade")
        diplo_cmd = _find_command_hint(cmds, ["diplomacia treaties", "diplomacia"], "diplomacia")
        org_cmd = _find_command_hint(cmds, ["szervezet lista", "szervezet"], "szervezet")

        desc = (
            f"**1. Áttekintés ({dash_cmd}):** az országod adatai hat lapfülön: gazdaság, belpolitika, "
            f"hadsereg, kutatás, diplomácia. **A legtöbb dolgot innen, gombokkal intézheted** (adó, költségvetés, "
            f"beruházás, gyártás, sorozás, kutatás, kémkedés…), a 🔮 gomb pedig megmutatja, mennyi pénz jön a körzáráskor.\n"
            f"**2. Gazdaság ({eco_cmd}):** adókulcs, a költségvetés felosztása, és beruházás az "
            f"adott körre jutó építési kapacitásból.\n"
            f"**3. Belpolitika ({pol_cmd}):** politikai erő (PP), rendeletek. Amit a **belügyek-és-infok** szobádba írsz, az magától "
            f"belügyként megy a GM-hez (egy üzenet = egy belügy, 📨 jelzi). Titkos belügyet a privát "
            f"szobádból küldhetsz: jobbklikk → Alkalmazások → **Belugy bekuldese**.\n"
            f"**4. Hadsereg, kutatás, kereskedelem ({mil_cmd}, {res_cmd}, {trd_cmd}):** hadiipar és hadosztályok felállítása, "
            f"a nyolc kutatási ág, nyersanyagvásárlás és -eladás.\n"
            f"**5. Diplomácia ({diplo_cmd}, {org_cmd}):** kétoldalú szerződések és nemzetközi szervezetek. Játékos nélküli (AI) országot is hívhatsz szövetségbe, azonnal válaszol."
        )
        embed = discord.Embed(title=cfg["title"], description=desc, color=cfg["color"])
        embed.set_footer(text="A témakörök parancsait az alsó menüben találod.")
        return embed

    allowed_roots = set(cfg["roots"])
    matched: list[str] = []
    for cmd in cmds:
        if _is_admin_or_gm_command(cmd):
            continue
        root = cmd.root_parent.name if cmd.root_parent else cmd.name
        if root in allowed_roots:
            desc_txt = cmd.description or "Nincs leírás"
            matched.append(f"• `/{cmd.qualified_name}` — {desc_txt}")

    matched.sort()

    if key == "politics":
        ctx_menus = _get_context_menus(bot)
        for cm in ctx_menus:
            if "rp ertekeles" in cm.name.lower() or "belugy" in cm.name.lower() or "affair" in cm.name.lower():
                matched.append(
                    f"• **Jobbklikk üzenetre → Alkalmazások → `{cm.name}`** — RP-poszt beküldése a GM-nek (több egymás utáni üzenet is lehet)"
                )

    embed = discord.Embed(
        title=cfg["title"],
        description="\n".join(matched)[:4000] if matched else "Ebben a kategóriában jelenleg nincs elérhető parancs.",
        color=cfg["color"],
    )
    if key == "economy":
        embed.add_field(
            name="📜 Gazdasági szabályok",
            value=(
                "• **Kötelező alapkiadások:** közigazgatás, jóléti, egészségügyi, oktatási, infrastruktúra- és kutatási minimum. Ami ezek fölé megy, abból jön fejlődés. Az építési kapacitás túllépése `2,2× / 3,5× / 5,0×` áron megy.\n"
                "• **Kincstár:** a GDP 50%-a fölötti tartalék évi `3%`-kal kopik. Pénzt GDP-növelés nélkül a `prestige`, `gold_reserve` és `foreign_aid` parancsokra lehet költeni."
            ),
            inline=False,
        )
    elif key == "military":
        embed.add_field(
            name="⚙️ Katonai fenntartás",
            value="• A fenntartás éves alapon számolódik, a költségvetés katonai keretéből megy. Olajhiánynál felár jár, olajkedvezmény nincs.",
            inline=False,
        )
    embed.set_footer(text="A parancslista élőben, a bot parancsaiból töltődik be.")
    return embed


def build_gm_admin_help_embed(bot=None) -> discord.Embed:
    embed = discord.Embed(
        title="🛡️ Admin & GM kézikönyv",
        description="A GM-ek és adminok parancsai:",
        color=discord.Color.red(),
    )
    cmds = _get_tree_commands(bot) if bot else []
    admin_lines: list[str] = []
    gm_country_lines: list[str] = []
    gm_system_lines: list[str] = []

    for cmd in cmds:
        if not _is_admin_or_gm_command(cmd):
            continue
        root = cmd.root_parent.name if cmd.root_parent else cmd.name
        entry = f"• `/{cmd.qualified_name}` — {cmd.description or 'Admin/GM parancs'}"
        if root in ("admin", "rp-admin") or cmd.name in ("admin_sugo", "admin_help"):
            admin_lines.append(entry)
        elif root in ("gm", "rp-gm"):
            gm_country_lines.append(entry)
        else:
            gm_system_lines.append(entry)

    admin_lines.sort()
    gm_country_lines.sort()
    gm_system_lines.sort()

    if admin_lines:
        embed.add_field(
            name="⚙️ Admin parancsok",
            value="\n".join(admin_lines)[:1024],
            inline=False,
        )
    if gm_country_lines:
        embed.add_field(
            name="🎭 GM ország- és politikakezelés",
            value="\n".join(gm_country_lines)[:1024],
            inline=False,
        )
    if gm_system_lines:
        embed.add_field(
            name="⚔️ GM: rendszer, háború, körzárás",
            value="\n".join(gm_system_lines)[:1024],
            inline=False,
        )
    if not (admin_lines or gm_country_lines or gm_system_lines):
        embed.add_field(
            name="Elérhető GM / admin parancsok",
            value="Nincs betöltött GM/admin parancs.",
            inline=False,
        )

    setup_cmd = _find_command_hint(cmds, ["rp-admin setup", "admin inditas", "admin setup"], "rp-admin setup")
    assign_cmd = _find_command_hint(cmds, ["rp-gm assign", "gm kioszt", "gm assign"], "rp-gm assign")
    close_cmd = _find_command_hint(cmds, ["kor close", "kor zaras"], "kor close")

    embed.add_field(
        name="📋 Gyors munkafolyamat",
        value=(
            f"1. {setup_cmd} — HOI4 térkép, tartományok, szektorok betöltése\n"
            f"2. {assign_cmd} — ország kiosztása, rang és 3 csatorna létrehozása\n"
            f"3. Jobbklikk egy RP-üzenetre → `Alkalmazások` → `RP Ertekeles` (vagy `/belpolitika varolista`)\n"
            f"4. {close_cmd} — körzárás, szimuláció, a `game.db` mentése"
        ),
        inline=False,
    )
    return embed


class HelpCategorySelect(discord.ui.Select):
    def __init__(self, bot: commands.Bot, user_id: int, include_staff: bool = False):
        self.bot = bot
        self.user_id = user_id
        options = [
            discord.SelectOption(label=cfg["label"], value=cfg["key"])
            for cfg in CATEGORY_CONFIG
        ]
        if include_staff:
            options.append(
                discord.SelectOption(
                    label="🛡️ GM & admin kézikönyv",
                    value="gm_admin",
                    description="Játékmesteri és adminisztrátori parancsok",
                )
            )
        super().__init__(placeholder="Válassz témakört...", min_values=1, max_values=1, options=options)

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.user_id:
            return await interaction.response.send_message(
                "Saját súgót a `/sugo` paranccsal nyithatsz.", ephemeral=True
            )
        embed = build_category_embed(self.bot, self.values[0])
        await interaction.response.edit_message(embed=embed, view=self.view)


class HelpView(discord.ui.View):
    def __init__(self, bot: commands.Bot, user_id: int, include_staff: bool = False):
        super().__init__(timeout=300)
        self.add_item(HelpCategorySelect(bot, user_id, include_staff=include_staff))


class HelpCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="sugo", description="Súgó: a játék parancsai témakörönként")
    async def sugo(self, interaction: discord.Interaction):
        include_staff = bool(is_gm(interaction) or is_admin(interaction))
        embed = build_category_embed(self.bot, "start")
        await interaction.response.send_message(
            embed=embed,
            view=HelpView(self.bot, interaction.user.id, include_staff=include_staff),
            ephemeral=True,
        )

    @app_commands.command(name="admin_sugo", description="GM és admin parancsok kézikönyve")
    async def admin_sugo(self, interaction: discord.Interaction):
        if not (is_gm(interaction) or is_admin(interaction)):
            return await interaction.response.send_message(
                "Ehhez GM vagy admin jogosultság szükséges.", ephemeral=True
            )
        await interaction.response.send_message(
            embed=build_gm_admin_help_embed(self.bot), ephemeral=True
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(HelpCog(bot))
