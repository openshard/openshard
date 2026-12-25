from clock.duration import humanize


def line(name: str, seconds: int) -> str:
    return f"{name}: {humanize(seconds)}"
