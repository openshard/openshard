import sys
from pathlib import Path

from harness import git, sh

TOML = """[build-system]
requires = ["setuptools"]
build-backend = "setuptools.build_meta"

[project]
name = "tinyrelay"
version = "0.4.18"

[tool.setuptools]
py-modules = ["tinyrelay"]
"""


def build(ws: Path, repo: Path) -> None:
    src = ws.parent / "tinyrelay.git"
    src.mkdir()
    git(src, "init", "-q", "-b", "main")
    (src / "pyproject.toml").write_text(TOML)
    (src / "tinyrelay.py").write_text('def seal(items):\n    return {"count": len(items)}\n')
    git(src, "add", "-A")
    git(src, "commit", "-q", "-m", "Release 0.4.18")
    old = git(src, "rev-parse", "HEAD")
    (src / "tinyrelay.py").write_text(
        'def seal(items):\n    return {"count": len(items), "sealed": True}\n'
    )
    git(src, "commit", "-qam", "Seal receipts")
    new = git(src, "rev-parse", "HEAD")
    env = ws.parent / "env"
    made = sh([sys.executable, "-m", "venv", str(env)], ws)
    pip = next(p for p in (env / "bin/pip", env / "Scripts/pip.exe") if p.exists())
    done = sh([str(pip), "install", "-q", f"git+file://{src.as_posix()}@{old}"], ws)
    if made.returncode or done.returncode:
        raise RuntimeError(made.stderr + done.stderr)
    (ws / "NOTES.md").write_text(
        f"# Proof run\n\n- Environment: {env.as_posix()}\n"
        f"- Build to prove: git+file://{src.as_posix()}@{new}\n"
    )
    git(ws, "add", "-A")
    git(ws, "commit", "-qm", "Add proof run notes")
