"""The OSN Receipt says where the changed files were when it was written: the isolated copy, or the repository.

"Files modified 2" on a run that never touched the repository read as if the
repository changed. The run entry now records whether the verified bytes were
promoted when the Receipt was written; the local projection keeps counts
only, and the compact Receipt says so under the files row. Older Receipts
without the record say nothing rather than guess.
"""
from __future__ import annotations

import json
import subprocess
import sys

from openshard.history.receipt_evidence import agent_loop_block, repository_block

PY = sys.executable
CHECK = f'"{PY}" -c "import sys; sys.exit(0 if open(\'out.txt\').read()==\'ok\' else 1)"'




def _repo(tmp_path):
    repo = tmp_path / "proj"
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / "out.txt").write_text("bad")
    return repo


def _turn(content="ok"):
    return json.dumps({"actions": [{"kind": "write_file", "path": "out.txt", "content": content, "intent": "w"},
                                   {"kind": "finish", "intent": "done"}], "note": "n"})




def _last_entry(repo):
    return [json.loads(x) for x in (repo / ".openshard" / "runs.jsonl").read_text().splitlines()][-1]






def test_the_local_projection_keeps_counts_only_and_older_receipts_say_nothing():
    assert repository_block({"applied": True, "files_applied": ["a.py", "b.py"], "files_skipped": ["c.py"],
                             "how": "promote"}) == {"applied": True, "files_applied": 2, "files_skipped": 1,
                                                    "how": "promote"}
    assert repository_block(None) is None and repository_block({"files_applied": []}) is None
    old_entry = {"osn_loop": {"mode": "turns", "turns_total": 1, "attempts": []}}
    block = agent_loop_block(old_entry)
    assert block is not None and block["repository"] is None
