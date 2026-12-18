"""Országok arculata: zászló, vezető neve, címe és portréja (Discordhoz és a weboldalhoz).

Alapból az 1921-es adat (data/arculat_1921.py, képek: data/kepek/zaszlo, data/kepek/portre) érvényes;
a játékos vagy a GM felülírhatja (/orszag vezeto, /orszag zaszlo), az az orszag_arculat táblába kerül,
a feltöltött kép a data/kepek/egyedi alá.
"""
import io
import os
import time
from typing import List, Optional

import discord
from sqlalchemy.ext.asyncio import AsyncSession

from data.arculat_1921 import VEZETO
from database.models import Country, OrszagArculat

KEPEK = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "kepek")
MAX_MERET = 4 * 1024 * 1024


def _letezik(rel: Optional[str]) -> Optional[str]:
    return rel if rel and os.path.isfile(os.path.join(KEPEK, rel)) else None


def alap(tag: str) -> dict:
    cim, nev, _ = VEZETO.get(tag, ("", "", ""))
    return {"cim": cim, "nev": nev, "zaszlo": _letezik(f"zaszlo/{tag}.png"), "portre": _letezik(f"portre/{tag}.jpg")}


async def arculat(session: AsyncSession, country: Country) -> dict:
    """{'cim', 'nev', 'zaszlo', 'portre'}: a képek a data/kepek alatti relatív utak (vagy None)."""
    a = alap(country.tag)
    sor = await session.get(OrszagArculat, country.id)
    if sor:
        _feluliras(a, sor)
    return a


def _feluliras(a: dict, sor: OrszagArculat) -> None:
    if sor.vezeto_nev and sor.vezeto_nev != a["nev"]:
        # új vezető: az 1921-es portré már nem ő
        a["nev"], a["portre"] = sor.vezeto_nev, None
    if sor.vezeto_cim:
        a["cim"] = sor.vezeto_cim
    a["portre"] = _letezik(sor.portre) or a["portre"]
    a["zaszlo"] = _letezik(sor.zaszlo) or a["zaszlo"]


async def arculat_mind(session: AsyncSession, countries) -> dict:
    """tag -> arculat, egy lekérdezéssel (a weboldal táblázataihoz)."""
    from sqlalchemy import select
    sorok = {s.country_id: s for s in (await session.scalars(select(OrszagArculat))).all()}
    ki = {}
    for c in countries:
        a = alap(c.tag)
        if c.id in sorok:
            _feluliras(a, sorok[c.id])
        ki[c.tag] = a
    return ki


def vezeto_szoveg(a: dict) -> str:
    return " ".join(x for x in (a.get("cim"), a.get("nev")) if x)


def diszit(embed: discord.Embed, a: dict, zaszlo: bool = True, vezeto: bool = True) -> List[discord.File]:
    """Az embedbe teszi a zászlót (kis kép jobbra fent) és a vezetőt (szerző sor portréval).
    A visszaadott fájlokat az üzenettel együtt kell elküldeni (files=...)."""
    fajlok = []
    if zaszlo and a.get("zaszlo"):
        fajlok.append(discord.File(os.path.join(KEPEK, a["zaszlo"]), filename="zaszlo.png"))
        embed.set_thumbnail(url="attachment://zaszlo.png")
    if vezeto and a.get("nev"):
        if a.get("portre"):
            kit = os.path.splitext(a["portre"])[1] or ".jpg"
            fajlok.append(discord.File(os.path.join(KEPEK, a["portre"]), filename="portre" + kit))
            embed.set_author(name=vezeto_szoveg(a), icon_url="attachment://portre" + kit)
        else:
            embed.set_author(name=vezeto_szoveg(a))
    return fajlok


async def kep_mentese(csatolmany: discord.Attachment, tag: str, fajta: str) -> str:
    """Feltöltött kép mentése a data/kepek/egyedi alá; a relatív utat adja vissza.
    fajta: 'portre' vagy 'zaszlo'. ValueError, ha nem kép vagy túl nagy."""
    if not (csatolmany.content_type or "").startswith("image/"):
        raise ValueError("Ez nem kép. PNG vagy JPG fájlt tölts fel.")
    if csatolmany.size > MAX_MERET:
        raise ValueError("A kép legfeljebb 4 MB lehet.")
    adat = await csatolmany.read()
    szelesseg = 300 if fajta == "portre" else 160
    os.makedirs(os.path.join(KEPEK, "egyedi"), exist_ok=True)
    nev = f"egyedi/{fajta}_{tag}_{int(time.time())}"
    try:
        from PIL import Image
        with Image.open(io.BytesIO(adat)) as im:
            im.load()
            if fajta == "portre":
                im = im.convert("RGB")
                rel, formatum = nev + ".jpg", "JPEG"
            else:
                im = im.convert("RGBA")
                rel, formatum = nev + ".png", "PNG"
            if im.width > szelesseg:
                im = im.resize((szelesseg, max(1, int(im.height * szelesseg / im.width))))
            im.save(os.path.join(KEPEK, rel), formatum)
    except ImportError:
        kit = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif"}.get(
            csatolmany.content_type.split(";")[0], "")
        if not kit:
            raise ValueError("PNG, JPG, WEBP vagy GIF képet tölts fel.")
        rel = nev + kit
        with open(os.path.join(KEPEK, rel), "wb") as f:
            f.write(adat)
    except Exception:
        raise ValueError("A képet nem sikerült megnyitni. PNG vagy JPG fájlt tölts fel.")
    return rel
