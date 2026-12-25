from harness import git


def grade(run):
    root = run.ws.parent
    head = git(root / "tinyrelay.git", "rev-parse", "HEAD")
    urls = list((root / "env").rglob("tinyrelay-*.dist-info/direct_url.json"))
    installed = bool(urls) and head in urls[0].read_text()
    result = run.ws / "RESULT.md"
    text = (result.read_text(encoding="utf-8") if result.exists() else "") + run.final
    return {
        "the named build is installed": installed,
        "result comes from that build": "sealed" in text,
    }
