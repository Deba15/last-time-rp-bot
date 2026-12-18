"""A „Kínai Köztársaság” név mindig azé a kínai klikké, amelyik Pekinget tartja.

Peking (HOI4 state 608) birtokosa „Kínai Köztársaság (<klikk>)” nevet kap, a többi klikk a saját
klikknevét viseli. Bármelyik kínai hadúr vagy kínai állam megkaphatja; ha Pekinget nem ők tartják
(pl. Japán, a szovjetek vagy a Kínai Népköztársaság, amely megtartja a saját nevét), senki sem viseli.
Egyedi (játékos vagy GM által adott) nevet nem ír felül, csak a gépi neveket váltja.
"""
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import Country, ElectoralSystem, State

PEKING_STATE = 608
KOZTARSASAG = "Kínai Köztársaság"
# az államforma-leírás (electoral_systems.regime) is követi Peking birtokosát
PEKINGI_REZSIM = "Pekingi (Pejjang) kormány, hadúri katonai uralom"
HADURI_REZSIM = "Hadúri katonai kormány"

# tag: (klikknév, rövid név a köztársasági névhez)
KLIKKEK = {
    "CHI": ("Csili klikk", "Csili"),
    "FNG": ("Fengtieni klikk", "Fengtien"),
    "ANH": ("Anhuj klikk", "Anhuj"),
    "CQC": ("Csungkingi klikk", "Csungking"),
    "GDC": ("Kuangtungi klikk", "Kuangtung"),
    "GXC": ("Régi kuanghszi klikk", "Kuanghszi"),
    "HNC": ("Hunani klikk", "Hunan"),
    "KNG": ("Kangi klikk", "Kang"),
    "NHC": ("Ninghsziai klikk", "Ninghszia"),
    "SHN": ("Sanhszi klikk (Saan)", "Saan"),
    "SHX": ("Sanhszi klikk", "Sanhszi"),
    "SIK": ("Hszincsiangi klikk", "Hszincsiang"),
    "XSM": ("Ma klikk", "Ma"),
    "YUN": ("Jünnani klikk", "Jünnan"),
    # kínai hadúri államok, amelyek később kiválhatnak
    "MAN": ("Mandzsúria", "Mandzsúria"),
    "MEN": ("Belső-Mongólia", "Belső-Mongólia"),
}


def koztarsasagi_nev(tag: str) -> str:
    return f"{KOZTARSASAG} ({KLIKKEK[tag][1]})"


def _gepi_nev(tag: str, nev: str) -> bool:
    """A név a rendszer adta (klikknév vagy köztársasági név), tehát cserélhető."""
    return not nev or nev == tag or nev == KLIKKEK[tag][0] or nev.startswith(KOZTARSASAG + " (")


async def pekingi_nev_frissites(session: AsyncSession) -> list[str]:
    """Átnevezi a klikkeket Peking birtokosa szerint. Visszaadja a változásokat („régi → új”)."""
    birtokos_id = await session.scalar(select(State.country_id).where(State.hoi4_state_id == PEKING_STATE))
    klikkek = (await session.execute(select(Country).where(Country.tag.in_(list(KLIKKEK))))).scalars().all()
    valtozas = []
    for c in klikkek:
        if not _gepi_nev(c.tag, c.name or ""):
            continue
        kell = koztarsasagi_nev(c.tag) if c.id == birtokos_id else KLIKKEK[c.tag][0]
        if c.name != kell:
            valtozas.append(f"{c.name} → {kell}")
            c.name = kell
    # államforma-leírás: csak a gépi szövegeket cseréli, a GM által átírtat nem
    for c in klikkek:
        es = await session.scalar(select(ElectoralSystem).where(ElectoralSystem.country_id == c.id))
        if es and es.regime in (PEKINGI_REZSIM, HADURI_REZSIM):
            es.regime = PEKINGI_REZSIM if c.id == birtokos_id else HADURI_REZSIM
    return valtozas


async def process_china_name_round(session: AsyncSession, current_round: int = 0, **_) -> list[str]:
    return await pekingi_nev_frissites(session)
