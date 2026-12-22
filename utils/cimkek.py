"""Belső kódok magyar feliratai a Discord-üzenetekhez. Ide kerül minden, amit több cog is kiír."""

GOV_LABELS_HU = {
    "democracy": "🏛️ Parlamentáris demokrácia",
    "fascism": "🦅 Totalitárius nacionalizmus / fasizmus",
    "communism": "☭ Kommunizmus / tanácsrendszer",
    "authoritarian": "👑 Autoriter / Monarchia",
    "monarchy": "👑 Monarchia",
}

ECON_LABELS_HU = {
    "free_market": "🏛️ Szabadpiaci kapitalizmus",
    "hybrid": "⚖️ Vegyes / irányított gazdaság",
    "planned": "🏭 Állami tervgazdaság",
}

BEKE_FELTETELEK = {
    "white_peace": "fehér béke",
    "annex_occupied": "az elfoglalt területek megtartása",
    "reparations_and_occupied": "területátadás és jóvátétel",
    "capitulation": "teljes kapituláció",
    "puppet": "bábállam létrehozása",
}

NYERSANYAG = {
    "steel": "acél", "oil": "kőolaj", "rubber": "gumi", "aluminium": "alumínium",
    "aluminum": "alumínium", "tungsten": "volfrám", "chromium": "króm", "coal": "szén",
}

ESEMENY = {
    "ARMS_TRANSFER": "fegyverszállítás", "CAMPAIGN": "kampány", "COUNTRY_DISSOLVED": "megszűnt ország",
    "COUP_RISK": "puccsveszély", "CURRENCY_REFORM": "valutareform", "ECONOMIC_REFORM": "gazdasági reform",
    "ELECTION": "választás", "EMERGENCY_DECREE": "vészrendelet", "FOREIGN_AID": "külföldi segély",
    "GLOBAL_CRISIS": "világválság", "GOLD_RESERVE": "aranytartalék", "HYPERINFLATION_ALERT": "hiperinfláció",
    "INTERNAL_AFFAIR": "belügy", "INVESTMENT": "beruházás", "MILITARY_DESERTION": "dezertálás",
    "MILITARY_TRAINING": "kiképzés", "MILITARY_UNDERFUNDED": "alulfinanszírozott hadsereg",
    "MONEY_PRINTING": "pénznyomtatás", "ORG_RESOLUTION": "szervezeti határozat", "PEACE_TREATY": "béke",
    "OCCUPATION": "megszállás", "LEAGUE": "Népszövetség", "PRESTIGE_PROJECT": "presztízsberuházás", "REARMAMENT": "újrafegyverkezés", "REGIME_CHANGE": "államforma-váltás",
    "REPARATION_DEFAULT": "elmaradt jóvátétel", "RESEARCH_COMPLETE": "kutatás kész",
    "RESISTANCE_FORMED": "ellenállás", "RESISTANCE_OP": "ellenállási akció", "RESISTANCE_TICK": "ellenállás",
    "RESOURCE_DEV": "nyersanyag-fejlesztés", "ROUND_SUMMARY": "körösszesítő", "SUBJECT_AUTONOMY": "alattvaló autonómiája",
    "SUBJECT_INDEPENDENCE": "függetlenné vált alattvaló", "SUBJECT_RELEASED": "elengedett alattvaló",
    "TAX_CHANGE": "adóváltozás", "TERRITORY_CHANGE": "területváltozás", "TOTAL_CAPITULATION": "kapituláció",
    "TRADE_CONTRACT": "kereskedelmi szerződés", "TRADE_DEFAULT": "elmaradt szállítás", "TRADE_EXPIRED": "lejárt szerződés",
    "WAR_CASUALTIES": "háborús veszteség", "WAR_DECLARED": "hadüzenet", "WAR_REPARATION_IMPOSED": "jóvátétel",
    "gm_event": "GM-esemény",
}


def felirat(nev: str) -> str:
    """Choice-felirat a zárójeles hatásleírás nélkül: '🏭 Állami tervgazdaság (magas …)' -> '🏭 Állami tervgazdaság'."""
    return nev.split(" (")[0]
