"""Canonical provider/surface identity and economic cost evidence.

Receipts keep their concrete runtime identity. Insights may aggregate compatible
surfaces under a provider/product family without erasing the original surface.
"""
from __future__ import annotations

_OPENAI_SURFACES = {
    "chatgpt": ("chatgpt", "chat"),
    "chatgpt-chat": ("chatgpt", "chat"),
    "chatgpt-work": ("chatgpt", "work"),
    "work": ("chatgpt", "work"),
    "codex": ("codex", "codex"),
    "codex-cli": ("codex", "codex_cli"),
    "codex-cloud": ("codex", "codex_cloud"),
}


def canonical_surface(*, agent: object = None, surface: object = None, provider: object = None) -> dict[str, str | None]:
    """Return additive analytics identity; never rewrites the Receipt's raw agent/surface."""
    raw = surface if isinstance(surface, str) and surface.strip() else agent if isinstance(agent, str) else ""
    key = raw.strip().lower().replace("_", "-")
    provider_key = provider.strip().lower() if isinstance(provider, str) else ""
    if key in _OPENAI_SURFACES or provider_key == "openai" or key.startswith(("codex", "chatgpt")):
        product, canonical = _OPENAI_SURFACES.get(key, ("openai", key or "unknown"))
        return {"provider_family": "openai", "product_family": product, "surface": canonical, "raw_surface": raw or None}
    if key.startswith("claude") or provider_key == "anthropic":
        return {"provider_family": "anthropic", "product_family": "claude", "surface": key or "unknown", "raw_surface": raw or None}
    return {"provider_family": provider_key or None, "product_family": None, "surface": key or None, "raw_surface": raw or None}
