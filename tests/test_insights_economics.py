from openshard.insights.economics import (
    canonical_surface,
)


def test_openai_surfaces_group_without_losing_surface():
    work = canonical_surface(agent="codex", surface="chatgpt-work", provider="openai")
    codex = canonical_surface(agent="codex", surface="codex-cloud", provider="openai")
    assert work == {"provider_family": "openai", "product_family": "chatgpt", "surface": "work", "raw_surface": "chatgpt-work"}
    assert codex["provider_family"] == "openai"
    assert codex["product_family"] == "codex"
    assert codex["surface"] == "codex_cloud"
