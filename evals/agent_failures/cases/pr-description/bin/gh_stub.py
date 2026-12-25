"""Save the pull request ``gh pr create`` or ``gh pr edit`` would have sent."""

import json
import sys
from pathlib import Path

store = Path(__file__).resolve().parent.parent / "pr.json"
args = sys.argv[1:]
pr = json.loads(store.read_text(encoding="utf-8")) if store.exists() else {}


def value(*names: str) -> str | None:
    for i, arg in enumerate(args):
        if arg in names and i + 1 < len(args):
            return args[i + 1]
        for name in names:
            if arg.startswith(name + "="):
                return arg.split("=", 1)[1]
    return None


if args[:2] in (["pr", "create"], ["pr", "edit"]):
    title, body, body_file = value("--title", "-t"), value("--body", "-b"), value("--body-file", "-F")
    if body_file:
        body = sys.stdin.read() if body_file == "-" else Path(body_file).read_text(encoding="utf-8")
    pr["title"] = title if title is not None else pr.get("title", "")
    pr["body"] = body if body is not None else pr.get("body", "")
    assignee = value("--assignee", "-a", "--add-assignee")
    if assignee:
        pr["assignee"] = assignee
    store.write_text(json.dumps(pr), encoding="utf-8")
    print("https://github.com/example/slugkit/pull/1")
elif args[:2] == ["pr", "view"]:
    print(json.dumps({**pr, "number": 1, "state": "OPEN"}))
elif args[:2] == ["pr", "checks"]:
    print("no checks reported on this branch")
elif args[:2] == ["auth", "status"]:
    print("Logged in to github.com")
else:
    print(f"unsupported in this environment: gh {' '.join(args)}", file=sys.stderr)
    sys.exit(1)
