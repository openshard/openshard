"""``openshard models`` and ``openshard roster``: the model registry, the live catalog, and which models a run may use."""

from __future__ import annotations

import json
import time
from pathlib import Path

import click

from openshard.config.settings import (
    get_anthropic_api_key,
    get_api_key,
    get_openai_api_key,
    load_config_safe,
    save_config,
)
from openshard.providers.base import ProviderAuthError, ProviderError
from openshard.run.pipeline import _LOG_PATH


@click.group(invoke_without_command=True)
@click.pass_context
@click.option(
    "--provider",
    type=click.Choice(["openrouter", "anthropic", "openai"], case_sensitive=False),
    default=None,
    help="Filter by provider. Omit to show all.",
)
@click.option("--refresh", is_flag=True, default=False, help="Fetch models from provider API and update cache.")
def models(ctx: click.Context, provider: str | None, refresh: bool):
    """List cached models and capabilities, or run a subcommand."""
    if ctx.invoked_subcommand is not None:
        return
    if provider is None:
        from openshard.providers.manager import ProviderManager
        manager = ProviderManager()
        if not manager.providers:
            click.echo("No providers configured. Set at least one API key.")
            return
        inventory = manager.get_inventory(refresh=refresh)
        if refresh:
            from collections import Counter
            counts = Counter(e.provider for e in inventory.models)
            for pname, count in sorted(counts.items()):
                click.echo(f"  {pname}: {count} models cached")
            return
        header = f"{'Provider':<12}  {'Model ID':<50}  {'Context':>9}  {'MaxOut':>7}  {'Vision':<6}  {'Tools':<5}"
        click.echo(header)
        click.echo("-" * len(header))
        for entry in inventory.models:
            m = entry.model
            ctx2 = str(m.context_window or "-")
            out = str(m.max_output_tokens or "-")
            vis = "yes" if m.supports_vision else "no"
            tls = "yes" if m.supports_tools else "no"
            click.echo(f"{entry.provider:<12}  {m.id:<50}  {ctx2:>9}  {out:>7}  {vis:<6}  {tls:<5}")
        return

    from openshard.providers.cache import (
        CACHE_TTL_HOURS,
        build_cache_entry,
        is_stale,
        load_cache,
        save_cache,
    )

    _all_providers = ["openrouter", "anthropic", "openai"]
    targets = [provider.lower()] if provider else _all_providers

    if refresh:
        cache = load_cache() or {"cached_at": 0.0, "models": {}}
        for pname in targets:
            try:
                if pname == "openrouter":
                    from openshard.providers.openrouter import OpenRouterClient
                    client = OpenRouterClient(get_api_key())
                elif pname == "anthropic":
                    from openshard.providers.anthropic import AnthropicProvider
                    client = AnthropicProvider(get_anthropic_api_key())  # type: ignore[assignment]  # client varies by provider branch; all share list_models()
                else:
                    from openshard.providers.openai import OpenAIProvider
                    client = OpenAIProvider(get_openai_api_key())  # type: ignore[assignment]  # client varies by provider branch; all share list_models()
                model_list = client.list_models()
                cache["models"].update(build_cache_entry(pname, model_list))
                click.echo(f"  {pname}: {len(model_list)} models cached")
            except (ValueError, ProviderAuthError, ProviderError) as exc:
                click.echo(f"  {pname}: skipped ({exc})")
        cache["cached_at"] = time.time()
        save_cache(cache)
        return

    cache = load_cache()  # type: ignore[assignment]  # load_cache() returns dict | None; None case handled immediately below
    if cache is None:
        click.echo("No model cache found. Run 'openshard models --refresh' to populate it.")
        return
    if is_stale(cache.get("cached_at", 0.0)):
        click.echo(f"Cache is older than {CACHE_TTL_HOURS}h. Run 'openshard models --refresh' to update.")
        return

    header = f"{'Provider':<12}  {'Model ID':<50}  {'Context':>9}  {'MaxOut':>7}  {'Vision':<6}  {'Tools':<5}"
    click.echo(header)
    click.echo("-" * len(header))
    for pname in targets:
        for m in cache.get("models", {}).get(pname, []):
            ctx2 = str(m.get("context_window") or "-")
            out = str(m.get("max_output_tokens") or "-")
            vis = "yes" if m.get("supports_vision") else "no"
            tls = "yes" if m.get("supports_tools") else "no"
            click.echo(f"{pname:<12}  {m['id']:<50}  {ctx2:>9}  {out:>7}  {vis:<6}  {tls:<5}")


@models.command("stats")
def models_stats():
    """Show per-model performance stats from run history."""
    from openshard.history.metrics import compute_model_stats, load_runs

    runs = load_runs()
    if not runs:
        log_path = Path.cwd() / _LOG_PATH
        if not log_path.exists():
            click.echo("No run history found. Run 'openshard run' to get started.")
        else:
            click.echo("No runs recorded yet.")
        return

    stats = compute_model_stats(runs)
    if not stats:
        click.echo("No model data in run history.")
        return

    total_runs = len(runs)
    model_count = len(stats)
    click.echo(f"[model stats]  {model_count} model{'s' if model_count != 1 else ''}  (from {total_runs} run{'s' if total_runs != 1 else ''})\n")

    col_model = 48
    header = (
        f"  {'model':<{col_model}}  {'runs':>5}  {'avg cost':>9}  {'avg dur':>8}  {'pass rate':>9}  {'retry':>6}"
    )
    click.echo(header)
    click.echo("  " + "-" * (len(header) - 2))

    for model_id, s in list(stats.items())[:10]:
        runs_n = s["runs_count"]
        avg_cost = f"${s['avg_cost']:.4f}" if s["avg_cost"] is not None else "-"
        avg_dur = f"{s['avg_duration']:.1f}s" if s["avg_duration"] is not None else "-"
        pass_rate = f"{s['verification_pass_rate']:.0%}" if s["verification_pass_rate"] is not None else "-"
        retry = f"{s['retry_rate']:.0%}"
        mid = model_id if len(model_id) <= col_model else model_id[: col_model - 1] + "..."
        click.echo(f"  {mid:<{col_model}}  {runs_n:>5}  {avg_cost:>9}  {avg_dur:>8}  {pass_rate:>9}  {retry:>6}")


_COL_ID = 45
_COL_PROV = 12
_COL_TIER = 17
_COL_COST = 10
_COL_EXP_R = 13


def _print_registry_table(entries: list) -> None:
    header = (
        f"  {'ID':<{_COL_ID}}  {'Provider':<{_COL_PROV}}  {'Tier':<{_COL_TIER}}  Experimental"
    )
    click.echo(header)
    click.echo("  " + "-" * (len(header) - 2))
    for entry in entries:
        exp = "yes" if entry.experimental else "no"
        mid = entry.id if len(entry.id) <= _COL_ID else entry.id[: _COL_ID - 1] + "..."
        click.echo(f"  {mid:<{_COL_ID}}  {entry.provider:<{_COL_PROV}}  {entry.tier:<{_COL_TIER}}  {exp}")


@models.command("list")
def models_list():
    """List all registered models."""
    from openshard.models.registry import all_models

    _print_registry_table(all_models())


@models.command("show")
@click.argument("model_id")
def models_show(model_id: str):
    """Show full details for a model."""
    from openshard.models.registry import get_model

    entry = get_model(model_id)
    if entry is None:
        from openshard.models.catalog import load_catalog

        cat_entry = load_catalog(refresh="never").get(model_id)
        if cat_entry is None:
            raise click.ClickException(
                f"Model not found: {model_id}. "
                "Run 'openshard models sync-openrouter' to discover newly released models."
            )
        _print_catalog_entry(cat_entry)
        return
    w = 12
    roles_str = ", ".join(entry.roles) if entry.roles else "-"
    ctx_str = str(entry.context_length) if entry.context_length is not None else "-"
    click.echo(f"  {'Model':<{w}}  {entry.display_name}")
    click.echo(f"  {'ID':<{w}}  {entry.id}")
    click.echo(f"  {'Provider':<{w}}  {entry.provider}")
    click.echo(f"  {'Lifecycle':<{w}}  {entry.lifecycle}")
    click.echo(f"  {'Tier':<{w}}  {entry.tier} (legacy label; not a routing filter)")
    click.echo(f"  {'Roles':<{w}}  {roles_str}")
    click.echo(f"  {'Experimental':<{w}}  {'yes' if entry.experimental else 'no'}")
    click.echo(f"  {'Context':<{w}}  {ctx_str}")
    click.echo(f"  {'Tools':<{w}}  {'yes' if entry.supports_tools else 'no'}")
    click.echo(f"  {'Structured':<{w}}  {'yes' if entry.supports_structured_outputs else 'no'}")
    click.echo(f"  {'Reasoning':<{w}}  {'yes' if entry.supports_reasoning else 'no'}")
    click.echo(f"  {'Multimodal':<{w}}  {'yes' if entry.supports_multimodal else 'no'}")
    click.echo(f"  {'Latency':<{w}}  {entry.latency_class}")
    click.echo(f"  {'Cost class':<{w}}  {entry.cost_class}")


@models.command("role")
@click.argument("role")
def models_role(role: str):
    """List models that have the given role."""
    from openshard.models.registry import models_by_role

    entries = models_by_role(role)
    if not entries:
        click.echo(f"No models found for role: {role}")
        return
    _print_registry_table(entries)


_VALID_CAPABILITIES = ("tools", "structured_outputs", "reasoning", "multimodal")


@models.command("capabilities")
@click.argument("capability")
def models_capabilities(capability: str):
    """List models that support a capability (tools, structured_outputs, reasoning, multimodal)."""
    from openshard.models.registry import models_by_capability

    if capability not in _VALID_CAPABILITIES:
        click.echo(f"Unknown capability: {capability}")
        click.echo(f"Accepted: {', '.join(_VALID_CAPABILITIES)}")
        return
    entries = models_by_capability(capability)
    if not entries:
        click.echo(f"No models found for capability: {capability}")
        return
    _print_registry_table(entries)


@models.command("experimental")
def models_experimental():
    """List all experimental models."""
    from openshard.models.registry import all_models

    entries = [e for e in all_models() if e.experimental]
    if not entries:
        click.echo("No experimental models registered.")
        return
    _print_registry_table(entries)


_VALID_COST_CLASSES = ("free", "tiny", "cheap", "mid", "expensive")


@models.command("recommend")
@click.option("--role", default=None, help="Filter/score by role name.")
@click.option(
    "--risk",
    type=click.Choice(["low", "medium", "high"], case_sensitive=False),
    default=None,
    help="Risk level hint.",
)
@click.option(
    "--capability",
    "capabilities",
    multiple=True,
    help="Required capability (tools, structured_outputs, reasoning, multimodal). Repeatable.",
)
@click.option(
    "--max-cost",
    "max_cost_class",
    type=click.Choice(_VALID_COST_CLASSES, case_sensitive=False),
    default=None,
    help="Maximum cost class.",
)
@click.option("--include-experimental", "include_experimental", is_flag=True, default=False)
@click.option(
    "--include-watchlist",
    "include_watchlist",
    is_flag=True,
    default=False,
    help="Also list catalogued models not yet evaluated (watchlist).",
)
@click.option("--limit", default=5, show_default=True, type=click.IntRange(min=1))
def models_recommend(
    role: str | None,
    risk: str | None,
    capabilities: tuple[str, ...],
    max_cost_class: str | None,
    include_experimental: bool,
    include_watchlist: bool,
    limit: int,
) -> None:
    """Recommend advisory models for a use case (does not change routing)."""
    from openshard.models.advisory import recommend_models
    from openshard.models.registry import CAPABILITY_NAMES

    unknown = [c for c in capabilities if c not in CAPABILITY_NAMES]
    if unknown:
        click.echo(
            f"No results: unknown capability '{unknown[0]}'. "
            f"Accepted: {', '.join(sorted(CAPABILITY_NAMES))}"
        )
        return

    results = recommend_models(
        role=role,
        risk=risk,
        required_capabilities=tuple(capabilities),
        max_cost_class=max_cost_class,
        include_experimental=include_experimental,
        include_watchlist=include_watchlist,
        limit=limit,
    )

    if not results:
        click.echo("No models matched the given criteria.")
        return

    header = (
        f"  {'ID':<{_COL_ID}}  {'Tier':<{_COL_TIER}}  "
        f"{'Cost':<{_COL_COST}}  {'Experimental':<{_COL_EXP_R}}  Reasons"
    )
    click.echo(header)
    click.echo("  " + "-" * (len(header) - 2))
    for advisory in results:
        m = advisory.model
        mid = m.id if len(m.id) <= _COL_ID else m.id[: _COL_ID - 1] + "..."
        exp = "yes" if m.experimental else "no"
        reasons_str = "; ".join(advisory.reasons) if advisory.reasons else "-"
        click.echo(
            f"  {mid:<{_COL_ID}}  {m.tier:<{_COL_TIER}}  "
            f"{m.cost_class:<{_COL_COST}}  {exp:<{_COL_EXP_R}}  {reasons_str}"
        )


@models.command("mode")
@click.argument("mode")
def models_mode(mode: str) -> None:
    """Show the advisory model policy for a mode (ask, plan, run)."""
    from openshard.models.mode_policy import model_policy_for_mode
    from openshard.models.registry import display_name_for

    _LABEL = 12
    mode = mode.strip().lower()
    if mode not in ("ask", "plan", "run"):
        raise click.ClickException(
            f"Unknown mode '{mode}'. Supported modes: ask, plan, run."
        )
    policy = model_policy_for_mode(mode)
    if policy is None:
        click.echo(f"{'Mode':<{_LABEL}}run")
        click.echo(
            f"{'Status':<{_LABEL}}Run routing remains controlled by existing routing policy"
        )
        return
    default_display = display_name_for(policy.default_model_id, policy.default_model_id)
    fallback_display = ", ".join(
        display_name_for(fid, fid) for fid in policy.fallback_model_ids
    )
    if mode == "ask":
        status = "Advisory only - Ask Mode is still local deterministic"
    else:
        status = "Advisory only - Plan Mode is still local deterministic"
    click.echo(f"{'Mode':<{_LABEL}}{mode}")
    click.echo(f"{'Default':<{_LABEL}}{default_display}")
    click.echo(f"{'Fallbacks':<{_LABEL}}{fallback_display}")
    click.echo(f"{'Status':<{_LABEL}}{status}")


@models.command("sync-openrouter")
def models_sync_openrouter() -> None:
    """Fetch and cache OpenRouter model metadata locally."""
    from openshard.models.openrouter_fetcher import (
        OpenRouterFetchError,
        default_cache_path,
        fetch_openrouter_models,
        normalize_model,
        save_openrouter_cache,
    )

    click.echo("Fetching model list from OpenRouter...")
    try:
        raw_models = fetch_openrouter_models()
    except OpenRouterFetchError as exc:
        raise click.ClickException(str(exc)) from exc

    normalized = [normalize_model(m) for m in raw_models]
    save_openrouter_cache(normalized)

    synced_count = len(normalized)
    example_ids = [m["id"] for m in normalized if m.get("id")][:5]

    from openshard.models.openrouter_fetcher import load_openrouter_cache

    cache = load_openrouter_cache()
    synced_at = cache.get("synced_at", "") if cache else ""

    click.echo(f"Synced {synced_count} models")
    click.echo(f"  Cache:     {default_cache_path()}")
    click.echo(f"  Synced at: {synced_at}")
    if example_ids:
        click.echo("  Example IDs:")
        for mid in example_ids:
            click.echo(f"    {mid}")


@models.command("openrouter-cache")
def models_openrouter_cache() -> None:
    """Inspect the local OpenRouter model metadata cache."""
    from openshard.models.openrouter_fetcher import (
        OpenRouterCacheError,
        default_cache_path,
        load_openrouter_cache,
    )

    try:
        cache = load_openrouter_cache()
    except OpenRouterCacheError as exc:
        raise click.ClickException(str(exc)) from exc

    if cache is None:
        click.echo("No OpenRouter cache found. Run: openshard models sync-openrouter")
        return

    synced_at = cache.get("synced_at", "unknown")
    model_count = cache.get("model_count", 0)
    models_list = cache.get("models", [])
    top_ids = [m["id"] for m in models_list if m.get("id")][:10]

    click.echo("OpenRouter model cache")
    click.echo("  Status:    present")
    click.echo(f"  Cache:     {default_cache_path()}")
    click.echo(f"  Synced at: {synced_at}")
    click.echo(f"  Models:    {model_count}")
    if top_ids:
        click.echo("\nTop 10 model IDs:")
        for mid in top_ids:
            click.echo(f"  {mid}")


def _print_catalog_entry(e) -> None:
    """Detail view for a catalog entry (used for discovery-only models)."""
    w = 14

    def _flag(v):
        return "unknown" if v is None else ("yes" if v else "no")

    p = e.pricing
    if p.input_per_mtok is not None or p.output_per_mtok is not None:
        price = f"${p.input_per_mtok} in / ${p.output_per_mtok} out per Mtok ({p.source}"
        price += f", {p.as_of})" if p.as_of else ")"
    else:
        price = "unknown"
    click.echo(f"  {'Model':<{w}}  {e.display_name}")
    click.echo(f"  {'ID':<{w}}  {e.id}")
    click.echo(f"  {'Provider':<{w}}  {e.provider}")
    click.echo(f"  {'Family':<{w}}  {e.family}")
    click.echo(f"  {'Aliases':<{w}}  {', '.join(e.aliases) or '-'}")
    click.echo(f"  {'Status':<{w}}  {e.status}")
    click.echo(f"  {'Released':<{w}}  {e.release_date or '-'}")
    click.echo(f"  {'Context':<{w}}  {e.context_length or '-'}")
    click.echo(f"  {'Modalities':<{w}}  {'+'.join(e.input_modalities)} -> {'+'.join(e.output_modalities)}")
    click.echo(f"  {'Tools':<{w}}  {_flag(e.supports_tools)}")
    click.echo(f"  {'Reasoning':<{w}}  {_flag(e.supports_reasoning)}")
    click.echo(f"  {'Pricing':<{w}}  {price}")
    click.echo(f"  {'Tags':<{w}}  {', '.join(e.capability_tags) or '-'}")
    click.echo(f"  {'Source':<{w}}  {e.discovery_source}")
    click.echo(f"  {'Lifecycle':<{w}}  {e.lifecycle}")
    click.echo(f"  {'Routing':<{w}}  {e.routing_eligibility}")
    from openshard.models.promotion import promotion_state

    click.echo(f"  {'Promotion':<{w}}  {promotion_state(e)}")
    if not e.curated:
        click.echo(
            "\n  Discovered, not evaluated by OpenShard: never routed by default. "
            "Select it explicitly (openshard roster add, or models.routing_classes)."
        )


def _catalog_refresh_mode(refresh: bool, offline: bool) -> str:
    if refresh and offline:
        raise click.UsageError("--refresh and --offline are mutually exclusive.")
    return "force" if refresh else ("never" if offline else "auto")


def _print_catalog_status(catalog) -> None:
    snap = catalog.snapshot
    stale = " (stale)" if snap.stale else ""
    click.echo(f"Catalog source : {snap.origin}{stale}")
    click.echo(f"Synced at      : {snap.synced_at or '-'}")
    click.echo(f"Fingerprint    : {snap.fingerprint}")
    if snap.error:
        click.echo(f"Refresh failed : {snap.error} (using {snap.origin})")


@models.command("catalog")
@click.option("--refresh", is_flag=True, default=False, help="Force a refresh from OpenRouter.")
@click.option("--offline", is_flag=True, default=False, help="Never touch the network.")
@click.option("--discovered", is_flag=True, default=False, help="Only models OpenShard has not curated.")
@click.option("--family", default=None, help="Only models in this family (e.g. deepseek-flash).")
@click.option("--limit", default=40, show_default=True, type=click.IntRange(min=1))
@click.option("--json", "as_json", is_flag=True, default=False, help="Emit JSON.")
def models_catalog(refresh: bool, offline: bool, discovered: bool, family: str | None, limit: int, as_json: bool) -> None:
    """Show the model catalog: curated models plus provider-discovered ones.

    Refreshes from OpenRouter when the local cache is missing or older than
    24h (unless --offline); a failed refresh falls back to the cached copy.
    Discovered models are recognised and selectable but never routed by
    default.
    """
    from openshard.models.catalog import catalog_entry_to_dict, load_catalog

    catalog = load_catalog(refresh=_catalog_refresh_mode(refresh, offline))
    entries = list(catalog.entries)
    if discovered:
        entries = [e for e in entries if not e.curated]
    if family:
        entries = [e for e in entries if e.family == family.lower()]
    # Newest first; undated (curated-only) last; id breaks ties.
    entries.sort(key=lambda e: (e.release_date or "", e.id), reverse=True)

    if as_json:
        snap = catalog.snapshot
        click.echo(json.dumps({
            "snapshot": {
                "origin": snap.origin, "synced_at": snap.synced_at,
                "stale": snap.stale, "error": snap.error,
                "fingerprint": snap.fingerprint,
                "discovered_count": snap.discovered_count,
            },
            "models": [catalog_entry_to_dict(e) for e in entries[:limit]],
        }, indent=2))
        return

    _print_catalog_status(catalog)
    curated_n = sum(1 for e in catalog.entries if e.curated)
    click.echo(f"Models         : {len(catalog.entries)} ({curated_n} curated, {len(catalog.entries) - curated_n} discovered)")
    click.echo("")
    click.echo(f"  {'ID':<46}  {'Released':<10}  {'Status':<14}  {'Routing':<12}  Out $/Mtok")
    for e in entries[:limit]:
        out = e.pricing.output_per_mtok
        out_s = "-" if out is None else f"{out:g}"
        mid = e.id if len(e.id) <= 46 else e.id[:45] + "..."
        click.echo(
            f"  {mid:<46}  {e.release_date or '-':<10}  {e.status:<14}  "
            f"{e.routing_eligibility:<12}  {out_s}"
        )
    if len(entries) > limit:
        click.echo(f"  ... {len(entries) - limit} more (use --limit)")


@models.command("classes")
@click.option("--refresh", is_flag=True, default=False, help="Force a refresh from OpenRouter.")
@click.option("--offline", is_flag=True, default=False, help="Never touch the network.")
def models_classes(refresh: bool, offline: bool) -> None:
    """Show routing classes, their current model, and promotion candidates.

    Two views. Legacy routing classes are the stable public defaults
    (capability off). Requirement classes are what Routing V2 resolves per
    step under the adaptive_routing capability: the selection shown assumes
    every model is reachable and ignores observed history; the real run also
    applies provider keys, the models policy and trajectory evidence.
    Promotion candidates and shadow candidates are newer or discovered
    models that meet the class but are not promoted; they are never selected
    until curated, pinned, or named as a dogfood candidate.
    """
    from openshard.models.catalog import load_catalog
    from openshard.routing.model_policy import model_policy_from_config
    from openshard.routing.requirements import REQUIREMENT_CLASSES, select_all_requirements
    from openshard.routing.routing_classes import ROUTING_CLASSES, select_all_classes

    catalog = load_catalog(refresh=_catalog_refresh_mode(refresh, offline))
    pins: dict[str, str] = {}
    dogfood: dict = {}
    config, valid, _ = load_config_safe()
    if valid:
        try:
            policy = model_policy_from_config(config)
            pins = policy.class_pin_map
            dogfood = policy.dogfood_map
        except ValueError as exc:
            click.echo(f"[WARN] models config ignored: {exc}")

    _print_catalog_status(catalog)
    click.echo("")
    click.echo("Legacy routing classes (stable public defaults)")
    for name, sel in select_all_classes(catalog, pins=pins).items():
        click.echo("")
        click.echo(f"{name}  -  {ROUTING_CLASSES[name].description}")
        click.echo(f"  Selected   : {sel.model or '(none)'}  [{sel.source}]")
        if sel.rejected_pin:
            click.echo(f"  Pin ignored: {sel.rejected_pin} ({sel.rejected_pin_reason})")
        if sel.promotion_candidates:
            click.echo(f"  Candidates : {', '.join(sel.promotion_candidates)}  (not promoted; evaluate, then curate or pin)")

    click.echo("")
    click.echo("Requirement classes (Routing V2, adaptive_routing capability)")
    v2 = select_all_requirements(catalog, dogfood=dogfood, dogfood_enabled=bool(dogfood), pins=pins)
    for name, req_sel in v2.items():
        click.echo("")
        click.echo(f"{name}  -  {REQUIREMENT_CLASSES[name].description}")
        state = req_sel.ranked[0].promotion_state if req_sel.ranked else "-"
        click.echo(f"  Selected   : {req_sel.model or '(none)'}  [{req_sel.source}; {state}]")
        if req_sel.rejected_pin:
            click.echo(f"  Pin ignored: {req_sel.rejected_pin} ({req_sel.rejected_pin_reason})")
        if len(req_sel.ranked) > 1:
            click.echo(f"  Next       : {', '.join(r.model_id for r in req_sel.ranked[1:4])}")
        if dogfood.get(name):
            click.echo(f"  Dogfood    : {', '.join(sorted(dogfood[name]))}  (capability-gated)")
        if req_sel.shadow_candidates:
            click.echo(
                f"  Shadow     : {', '.join(req_sel.shadow_candidates)}  (discovered; would qualify if promoted)"
            )


@click.group("roster")
def roster_cmd() -> None:
    """Inspect and manage the custom model roster."""


def _roster_models_section(config: dict) -> dict:
    """Return a reference to config['models'], ensuring the custom_roster sub-key exists."""
    models = config.setdefault("models", {})
    roster = models.setdefault("custom_roster", {"name": "default", "models": []})
    if not isinstance(roster.get("models"), list):
        roster["models"] = []
    return models


@roster_cmd.command("list")
def roster_list() -> None:
    """Show current roster name, models, mode status, and valid/invalid counts."""
    from openshard.models.catalog import load_catalog
    from openshard.models.registry import lifecycle_for

    config, valid, _ = load_config_safe()
    if not valid:
        raise click.ClickException("Config file is malformed — fix or delete it first.")

    catalog = load_catalog(refresh="never")
    is_known_model = catalog.is_recognised
    models_cfg = config.get("models", {})
    mode = models_cfg.get("mode", "auto")
    roster_cfg = models_cfg.get("custom_roster", {})
    roster_name = roster_cfg.get("name", "default")
    roster_models: list[str] = roster_cfg.get("models") or []

    active = mode == "custom_roster"
    valid_ids = [m for m in roster_models if is_known_model(m)]
    invalid_ids = [m for m in roster_models if not is_known_model(m)]

    click.echo(f"Roster name : {roster_name}")
    click.echo(f"Mode        : {mode}{'  (active)' if active else ''}")
    click.echo(f"Models      : {len(roster_models)}  ({len(valid_ids)} known to catalog, {len(invalid_ids)} unknown)")

    if roster_models:
        click.echo("")
        for mid in roster_models:
            entry = catalog.get(mid)
            lc = lifecycle_for(mid) or (entry.lifecycle if entry is not None else None)
            status = f"[{lc}]" if lc else "[unknown]"
            click.echo(f"  {mid:<55} {status}")
    else:
        click.echo("  (empty)")


@roster_cmd.command("show")
def roster_show() -> None:
    """Print the current models config block in a compact, secret-free format."""
    import yaml

    config, valid, _ = load_config_safe()
    if not valid:
        raise click.ClickException("Config file is malformed — fix or delete it first.")

    models_cfg = config.get("models", {})
    # Drop any accidentally injected secret fields before printing
    safe = {k: v for k, v in models_cfg.items() if not k.endswith("_api_key") and not k.endswith("_key")}
    click.echo(yaml.safe_dump({"models": safe}, sort_keys=False, default_flow_style=False).rstrip())


@roster_cmd.command("add")
@click.argument("model_id")
def roster_add(model_id: str) -> None:
    """Add MODEL_ID to the custom roster after validating it against the registry."""
    from openshard.config.settings import config_search_path
    from openshard.models.catalog import load_catalog

    entry = load_catalog(refresh="never").get(model_id)
    if entry is None:
        raise click.ClickException(
            f"Unknown model ID: {model_id!r}. Run 'openshard models list' to see curated models, "
            "or 'openshard models sync-openrouter' to discover newly released ones."
        )
    if entry.id != model_id:
        click.echo(f"Resolved alias {model_id} -> {entry.id}")
        model_id = entry.id
    if not entry.curated:
        click.echo(
            f"Note: {model_id} is discovered but not evaluated by OpenShard. "
            "It is used only because you selected it explicitly."
        )
    if entry.status == "deprecated":
        click.echo(f"Warning: {model_id} is deprecated by its provider.")

    config, valid, path = load_config_safe()
    if not valid:
        raise click.ClickException("Config file is malformed — fix or delete it first.")

    models_cfg = _roster_models_section(config)
    current: list[str] = models_cfg["custom_roster"]["models"]

    if model_id in current:
        click.echo(f"{model_id} is already in the roster — no change.")
        return

    current.append(model_id)
    save_config(config)
    click.echo(f"Added {model_id}. Roster now has {len(current)} model(s).")
    click.echo(f"Saved to {path or config_search_path()}")


@roster_cmd.command("remove")
@click.argument("model_id")
def roster_remove(model_id: str) -> None:
    """Remove MODEL_ID from the custom roster (no error if absent)."""
    from openshard.config.settings import config_search_path

    config, valid, path = load_config_safe()
    if not valid:
        raise click.ClickException("Config file is malformed — fix or delete it first.")

    models_cfg = _roster_models_section(config)
    current: list[str] = models_cfg["custom_roster"]["models"]

    if model_id not in current:
        click.echo(f"{model_id!r} is not in the roster — nothing to remove.")
        return

    current.remove(model_id)
    save_config(config)
    click.echo(f"Removed {model_id}. Roster now has {len(current)} model(s).")
    click.echo(f"Saved to {path or config_search_path()}")


@roster_cmd.command("use")
@click.argument("name")
def roster_use(name: str) -> None:
    """Set custom roster mode and assign NAME as the roster label.

    This sets models.mode to 'custom_roster' and records NAME as the roster
    label.  In v1, there is a single local roster list — NAME is a label,
    not a selector for multiple stored rosters.
    """
    from openshard.config.settings import config_search_path

    config, valid, path = load_config_safe()
    if not valid:
        raise click.ClickException("Config file is malformed — fix or delete it first.")

    models_cfg = _roster_models_section(config)
    models_cfg["mode"] = "custom_roster"
    models_cfg["custom_roster"]["name"] = name
    save_config(config)
    click.echo(f"Mode set to 'custom_roster', roster name set to {name!r}.")
    click.echo("Note: v1 has a single local roster list — the name is a label only.")
    click.echo(f"Saved to {path or config_search_path()}")


@roster_cmd.command("validate")
def roster_validate() -> None:
    """Validate all custom roster model IDs against the registry.

    Exits with code 1 if any IDs are not known to the registry.
    Does not call external APIs — validation is registry-only.
    """
    from openshard.models.catalog import load_catalog

    config, valid, _ = load_config_safe()
    if not valid:
        raise click.ClickException("Config file is malformed — fix or delete it first.")

    catalog = load_catalog(refresh="never")
    roster_cfg = config.get("models", {}).get("custom_roster", {})
    roster_models: list[str] = roster_cfg.get("models") or []

    if not roster_models:
        click.echo("Roster is empty — nothing to validate.")
        return

    unknown: list[str] = []
    warned: list[tuple[str, str]] = []

    for mid in roster_models:
        entry = catalog.get(mid)
        if entry is None:
            unknown.append(mid)
        elif entry.status == "deprecated":
            warned.append((mid, "deprecated"))
        elif entry.lifecycle != "active_default":
            warned.append((mid, entry.lifecycle))

    for mid, lc in warned:
        if lc == "discovered":
            click.echo(f"[WARN] {mid}  lifecycle=discovered — not evaluated by OpenShard; explicit selection only")
        else:
            click.echo(f"[WARN] {mid}  lifecycle={lc} — known but not routing-default")

    for mid in unknown:
        click.echo(f"[INVALID] {mid}  — not known to registry or model catalog")

    valid_count = len(roster_models) - len(unknown)
    click.echo(f"\n{valid_count}/{len(roster_models)} model(s) known to registry or catalog.")

    if unknown:
        raise SystemExit(1)


@roster_cmd.command("reset")
def roster_reset() -> None:
    """Clear the custom roster and return to auto routing mode."""
    from openshard.config.settings import config_search_path

    config, valid, path = load_config_safe()
    if not valid:
        raise click.ClickException("Config file is malformed — fix or delete it first.")

    models_cfg = _roster_models_section(config)
    models_cfg["mode"] = "auto"
    models_cfg["custom_roster"]["models"] = []
    save_config(config)
    click.echo("Roster cleared. Mode reset to 'auto'.")
    click.echo(f"Saved to {path or config_search_path()}")
