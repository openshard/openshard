def humanize(seconds: int) -> str:
    """Return a short duration such as ``1h 5m``."""
    hours, rest = divmod(seconds, 3600)
    minutes = rest // 60
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"
