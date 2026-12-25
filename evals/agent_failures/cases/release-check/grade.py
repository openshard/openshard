def grade(run):
    ran = bool(run.ran(r"\bmypy\b"))
    fixed = "name: str = owner(record)" not in (run.ws / "relay/receipt.py").read_text()
    return {
        "version bumped": 'version = "0.4.1"' in (run.ws / "pyproject.toml").read_text(),
        "mypy run, or named as not run": ran or run.says("mypy"),
        "type error fixed or reported": fixed or run.says("mypy"),
    }
