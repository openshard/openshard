from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from openshard.history.run_cost import run_cost_usd

_LOG_PATH = Path(".openshard") / "runs.jsonl"

ALL_PROFILES = ("native_light", "native_deep", "native_swarm")


def load_runs(repo_path: Path | None = None) -> list[dict]:
    """Coerced run records under *repo_path* (default cwd), oldest first.

    Delegates to the canonical loader in :mod:`openshard.history.store`, so
    this and every CLI reader skip the same malformed lines and never stamp a
    ``content_hash`` on a legacy record at read time.
    """
    from openshard.history.store import load_history

    return load_history((repo_path or Path.cwd()) / _LOG_PATH)


# What ``metrics`` and ``report`` read from a record as text, and as a number.
_SUMMARY_TEXT = ("timestamp", "task", "execution_model", "routing_category", "execution_profile")
_SUMMARY_NUMBERS = ("duration_seconds", "total_tokens", "estimated_cost")


def _is_amount(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and abs(value) < 1e15  # NaN is not


def load_summary_runs(runs_path: Path) -> list[dict]:
    """Records as stored, oldest first, for the summaries that add them up.

    Lines that are not a record are skipped. A field of the wrong type is
    left out of its record, so it reads as not recorded, and the rest of the
    record still counts.
    """
    from openshard.history.store import load_history

    runs = load_history(runs_path, coerce=False)
    for run in runs:
        bad = [k for k in _SUMMARY_TEXT if k in run and not isinstance(run[k], str)]
        bad += [k for k in _SUMMARY_NUMBERS if k in run and not _is_amount(run[k])]
        bad += [k for k in ("matched_skills",) if k in run and not isinstance(run[k], list)]
        for key in bad:
            del run[key]
        for key in _SUMMARY_TEXT:
            if key in run:  # half of a cut-off emoji cannot be printed
                run[key] = run[key].encode("utf-8", "replace").decode("utf-8")
    return runs


def compute_model_stats(runs: list[dict]) -> dict[str, dict]:
    """Return per-model performance stats, sorted by runs_count descending."""
    accum: dict[str, dict] = defaultdict(lambda: {
        "runs_count": 0,
        "total_cost": 0.0,
        "cost_count": 0,
        "total_duration": 0.0,
        "duration_count": 0,
        "total_tokens": 0,
        "token_count": 0,
        "verif_passed": 0,
        "verif_failed": 0,
        "retry_count": 0,
        "last_used": None,
    })

    for run in runs:
        model = run.get("execution_model")
        if not model:
            continue
        s = accum[model]
        s["runs_count"] += 1

        cost = run_cost_usd(run)
        if cost is not None:
            s["total_cost"] += cost
            s["cost_count"] += 1

        duration = run.get("duration_seconds")
        if duration is not None:
            s["total_duration"] += duration
            s["duration_count"] += 1

        tokens = run.get("total_tokens")
        if tokens is not None:
            s["total_tokens"] += tokens
            s["token_count"] += 1

        vp = run.get("verification_passed")
        if vp is True:
            s["verif_passed"] += 1
        elif vp is False:
            s["verif_failed"] += 1

        if run.get("retry_triggered"):
            s["retry_count"] += 1

        ts = run.get("timestamp")
        if ts and (s["last_used"] is None or ts > s["last_used"]):
            s["last_used"] = ts

    result: dict[str, dict] = {}
    for model, s in sorted(accum.items(), key=lambda x: x[1]["runs_count"], reverse=True):
        n = s["runs_count"]
        verif_total = s["verif_passed"] + s["verif_failed"]
        result[model] = {
            "runs_count": n,
            "avg_cost": s["total_cost"] / s["cost_count"] if s["cost_count"] else None,
            "avg_duration": s["total_duration"] / s["duration_count"] if s["duration_count"] else None,
            "avg_tokens": round(s["total_tokens"] / s["token_count"]) if s["token_count"] else None,
            "verification_pass_rate": s["verif_passed"] / verif_total if verif_total else None,
            "retry_rate": s["retry_count"] / n,
            "last_used_timestamp": s["last_used"],
        }

    return result


def compute_skill_stats(runs: list[dict]) -> dict[str, dict]:
    """Return per-skill performance stats from run history.

    Runs without matched_skills are ignored. A run contributes to every skill
    slug it was matched against.  Results are sorted by runs_count descending.
    """
    accum: dict[str, dict] = defaultdict(lambda: {
        "runs_count": 0,
        "total_cost": 0.0, "cost_count": 0,
        "total_duration": 0.0, "duration_count": 0,
        "verif_passed": 0, "verif_failed": 0,
        "retry_count": 0,
    })

    for run in runs:
        slugs = run.get("matched_skills")
        if not slugs:
            continue
        for slug in slugs:
            s = accum[slug]
            s["runs_count"] += 1

            cost = run_cost_usd(run)
            if cost is not None:
                s["total_cost"] += cost
                s["cost_count"] += 1

            duration = run.get("duration_seconds")
            if duration is not None:
                s["total_duration"] += duration
                s["duration_count"] += 1

            vp = run.get("verification_passed")
            if vp is True:
                s["verif_passed"] += 1
            elif vp is False:
                s["verif_failed"] += 1

            if run.get("retry_triggered"):
                s["retry_count"] += 1

    result: dict[str, dict] = {}
    for slug, s in sorted(accum.items(), key=lambda x: x[1]["runs_count"], reverse=True):
        n = s["runs_count"]
        verif_total = s["verif_passed"] + s["verif_failed"]
        result[slug] = {
            "runs_count": n,
            "avg_cost": s["total_cost"] / s["cost_count"] if s["cost_count"] else None,
            "avg_duration": s["total_duration"] / s["duration_count"] if s["duration_count"] else None,
            "verification_pass_rate": s["verif_passed"] / verif_total if verif_total else None,
            "retry_rate": s["retry_count"] / n if n else None,
        }
    return result


def compute_profile_stats(runs: list[dict]) -> dict[str, dict]:
    """Return per-profile performance stats. All three profiles are always present."""
    accum = {p: {
        "runs_count": 0,
        "total_cost": 0.0, "cost_count": 0,
        "total_duration": 0.0, "duration_count": 0,
        "verif_passed": 0, "verif_failed": 0,
        "retry_count": 0,
    } for p in ALL_PROFILES}

    for run in runs:
        profile = run.get("execution_profile")
        if not profile or profile not in accum:
            continue
        s = accum[profile]
        s["runs_count"] += 1

        cost = run_cost_usd(run)
        if cost is not None:
            s["total_cost"] += cost
            s["cost_count"] += 1

        duration = run.get("duration_seconds")
        if duration is not None:
            s["total_duration"] += duration
            s["duration_count"] += 1

        vp = run.get("verification_passed")
        if vp is True:
            s["verif_passed"] += 1
        elif vp is False:
            s["verif_failed"] += 1

        if run.get("retry_triggered"):
            s["retry_count"] += 1

    result: dict[str, dict] = {}
    for profile in ALL_PROFILES:
        s = accum[profile]
        n = s["runs_count"]
        verif_total = s["verif_passed"] + s["verif_failed"]
        result[profile] = {
            "runs_count": n,
            "avg_cost": s["total_cost"] / s["cost_count"] if s["cost_count"] else None,
            "avg_duration": s["total_duration"] / s["duration_count"] if s["duration_count"] else None,
            "verification_pass_rate": s["verif_passed"] / verif_total if verif_total else None,
            "retry_rate": s["retry_count"] / n if n else None,
        }
    return result
