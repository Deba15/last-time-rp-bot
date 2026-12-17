def format_number(n: float, decimals: int = 0) -> str:
    """Format a number with comma separators."""
    if decimals == 0:
        return f"{int(n):,}"
    return f"{n:,.{decimals}f}"

def format_large_number(n: float) -> str:
    """Format a large number with suffixes (K, M, B, T)."""
    abs_n = abs(n)
    if abs_n >= 1_000_000_000_000:
        return f"{n / 1_000_000_000_000:.2f}T"
    if abs_n >= 1_000_000_000:
        return f"{n / 1_000_000_000:.2f}B"
    if abs_n >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    if abs_n >= 1_000:
        return f"{n / 1_000:.2f}K"
    return f"{n:.2f}"

def format_percentage(n: float, decimals: int = 1) -> str:
    """Format a decimal as a percentage with sign."""
    pct = n * 100
    sign = "+" if pct > 0 else ""
    return f"{sign}{pct:.{decimals}f}%"

def format_currency(n: float, symbol: str = '$') -> str:
    """Format a number as currency."""
    if n < 0:
        return f"-{symbol}{format_large_number(abs(n))}"
    return f"{symbol}{format_large_number(n)}"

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
