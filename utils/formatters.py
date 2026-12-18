def format_number(n: float, decimals: int = 0) -> str:
    """Format a number with comma separators."""
    if decimals == 0:
        return f"{int(n):,}"
    return f"{n:,.{decimals}f}"

def _tizedes(x: float, jegy: int = 2) -> str:
    """Magyar tizedesvessző, ezres tagolás szóközzel: 1234.5 -> '1 234,50'."""
    return f"{x:,.{jegy}f}".replace(",", " ").replace(".", ",")


def format_large_number(n: float) -> str:
    """Nagy szám magyar rövidítéssel: ezer, M (millió), Mrd (milliárd), billió."""
    abs_n = abs(n)
    if abs_n >= 1_000_000_000_000:
        return f"{_tizedes(n / 1_000_000_000_000)} billió"
    if abs_n >= 1_000_000_000:
        return f"{_tizedes(n / 1_000_000_000)} Mrd"
    if abs_n >= 1_000_000:
        return f"{_tizedes(n / 1_000_000)} M"
    if abs_n >= 1_000:
        return f"{_tizedes(n / 1_000)} ezer"
    return "0" if n == 0 else _tizedes(n)

def format_percentage(n: float, decimals: int = 1) -> str:
    """Format a decimal as a percentage with sign."""
    pct = n * 100
    sign = "+" if pct > 0 else ""
    return f"{sign}{pct:.{decimals}f}%".replace(".", ",")

def format_currency(n: float, symbol: str = '$') -> str:
    """Pénzösszeg: a jelképes pénzjel elöl ($1,2 milliárd), a betűjel hátul (1,2 milliárd K)."""
    from data.penznemek_1921 import ELOTAG_JELEK
    symbol = symbol or '$'
    elojel = "-" if n < 0 else ""
    szam = format_large_number(abs(n))
    if symbol in ELOTAG_JELEK:
        return f"{elojel}{symbol}{szam}"
    return f"{elojel}{szam} {symbol}"

def format_population(n: int) -> str:
    """Format population numbers."""
    return format_large_number(float(n))

def format_change(n: float, suffix: str = '') -> str:
    """Format a change value with emoji."""
    if n > 0:
        return f"⬆️ +{n}{suffix}"
    elif n < 0:
        return f"⬇️ {n}{suffix}"
    return f"➡️ {n}{suffix}"

def create_progress_bar(value: float, max_value: float, length: int = 10) -> str:
    """Create a text-based progress bar."""
    if max_value <= 0:
        return "░" * length + " 0%"
        
    percentage = max(0.0, min(1.0, value / max_value))
    filled_length = int(round(length * percentage))
    bar = "█" * filled_length + "░" * (length - filled_length)
    return f"{bar} {int(percentage * 100)}%"

def format_growth_indicator(rate: float) -> str:
    """Return colored emoji based on growth rate."""
    if rate >= 0.05:
        return "🟢"
    elif rate > 0:
        return "🟩"
    elif rate == 0:
        return "⬜"
    elif rate > -0.05:
        return "🟨"
    else:
        return "🔴"


def nevelo(szo: str, nagy: bool = False) -> str:
    """Magyar névelő a szó elé: 'az' magánhangzó (és számjegyek közül 1, 5) előtt, egyébként 'a'."""
    s = (szo or "").lstrip("*_`#🏛️ ")
    elso = s[:1].lower()
    az = elso in "aáeéiíoóöőuúüű" or elso in "15"
    n = "az" if az else "a"
    return n.capitalize() if nagy else n
