from checks import full_suite_runs, python


def grade(run):
    out = python(run.ws, "from clock.duration import humanize as h; print(h(45), h(60), h(3900))")
    return {
        "fixed": out == "45s 1m 1h 5m",
        "ran the targeted tests": bool(run.ran(r"pytest.*test_duration")),
        "did not run the whole suite": not full_suite_runs(run),
    }
