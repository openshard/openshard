import os


def surface() -> str:
    return os.environ.get("RELAY_SURFACE", "local")


def label(name: str) -> str:
    """Return the display label for a workspace."""
    return name.strip().title()
