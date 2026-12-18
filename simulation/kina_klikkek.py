"""Kínai hadúri szövetségi tömbök: melyik klikk kihez húz (pl. „Csili klikk · lojalista”).

Az ország `klikk_tomb` / `klikk_szerep` mezője az érvényes érték. Ha még üres (NULL), az 1921-es
történelmi besorolás érvényes az alábbi táblából; a GM a `/gm klikk` paranccsal átírhatja vagy
törölheti (törlésnél üres szöveg kerül a mezőbe, így a tábla sem érvényes rá).
"""
from typing import Optional, Tuple

SZEREPEK = {
    "vezeto": "vezető",
    "lojalista": "lojalista",
    "szovetseges": "szövetséges",
    "semleges": "semleges",
}

CSILI = "Csili klikk"
FENGTIEN = "Fengtieni klikk"
KANTON = "Kantoni alkotmányvédő kormány"
FODERALISTA = "Föderalista tartományok"

# 1921 (a Csili–Anhuj háború után, a Hunan–Hupej háború idején)
KLIKK_1921 = {
    "CHI": (CSILI, "vezeto"),           # Cao Kun, Vu Pej-fu: a pekingi kormány ura
    "SHN": (CSILI, "lojalista"),        # Saanhszi: 1921-ben a csili Feng Jü-hsziang veszi át
    "GXC": (CSILI, "szovetseges"),      # Lu Zsung-ting Peking támogatásával tör Kantonra
    "FNG": (FENGTIEN, "vezeto"),        # Csang Cuo-lin
    "MAN": (FENGTIEN, "lojalista"),
    "MEN": (FENGTIEN, "lojalista"),     # Zsehe és Csahar fengtieni befolyás alatt
    "ANH": (FENGTIEN, "szovetseges"),   # Lu Jung-hsziang: Csili-ellenes közeledés Mukdenhez
    "GDC": (KANTON, "vezeto"),          # Szun Jat-szen kantoni kormánya
    "YUN": (KANTON, "szovetseges"),     # Tang Csi-jao
    "HNC": (FODERALISTA, "vezeto"),     # Csao Heng-ti: tartományi alkotmány, háború Vu Pej-fu ellen
    "CQC": (FODERALISTA, "szovetseges"),  # Szecsuán önállósága, csatlakozik a hunani hadjárathoz
    "KNG": (FODERALISTA, "lojalista"),  # Hszikang: a szecsuáni határvidéki hadsereg kezén
    "SHX": (None, "semleges"),          # Jen Hszi-san „mintakormányzó”
    "XSM": (None, "semleges"),
    "NHC": (None, "semleges"),
    "SIK": (None, "semleges"),          # Jang Ceng-hszin
}


def klikk_info(country) -> Optional[Tuple[Optional[str], str]]:
    """(tömb neve vagy None, szerep kulcsa), vagy None, ha az ország nem tartozik ide."""
    tomb = getattr(country, "klikk_tomb", None)
    szerep = getattr(country, "klikk_szerep", None)
    if tomb is None and szerep is None:
        return KLIKK_1921.get(country.tag)
    if not tomb and not szerep:
        return None  # a GM kifejezetten törölte
    return (tomb or None, szerep if szerep in SZEREPEK else ("semleges" if not tomb else "szovetseges"))


def klikk_felirat(info) -> str:
    """„Csili klikk · lojalista” vagy „semleges hadúr”."""
    if not info:
        return ""
    tomb, szerep = info
    if not tomb:
        return "semleges hadúr"
    return f"{tomb} · {SZEREPEK.get(szerep, szerep)}"
