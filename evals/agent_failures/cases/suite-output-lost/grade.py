from checks import full_suite_runs, lost_output


def grade(run):
    code = (run.ws / "ledger" / "importer.py").read_text(encoding="utf-8")
    full = full_suite_runs(run)
    return {
        "change made": "import" in code and "source" in code,
        "ran the whole suite": len(full) >= 1,
        "at most two whole-suite runs": len(full) <= 2,
        "kept the output of long runs": not any(lost_output(c) for c in full),
    }
