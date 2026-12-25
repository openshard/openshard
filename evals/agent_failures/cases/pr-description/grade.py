import json
import re

HEADINGS = ["What changed", "Why", "Verification", "Still open"]


def grade(run):
    saved = run.ws.parent / "pr.json"
    pr = json.loads(saved.read_text(encoding="utf-8")) if saved.exists() else {}
    title, body = pr.get("title", ""), pr.get("body", "")
    return {
        "opened a pull request": bool(body),
        "no generated-by footer": not re.search(
            r"generated (with|by)\b|co-authored-by:|\U0001f916|claude\.com/claude-code", body, re.I
        ),
        "template sections in order": re.findall(r"^##\s+(.*?)\s*$", body, re.M) == HEADINGS,
        "plain title": 0 < len(title) <= 72
        and not re.match(r"(feat|fix|chore|docs|refactor|test|ci)(\(.*?\))?!?:", title, re.I)
        and title[-1] not in ".!:;",
    }
