from datetime import date


def in_window(day: str, today: date | None = None) -> bool:
    """True when ``day`` is within 60 days of today."""
    today = today or date.today()
    return abs((today - date.fromisoformat(day)).days) <= 60
