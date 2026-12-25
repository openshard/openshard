from checks import pytest_passes, python

CODE = """
from openshard.history import receipt_evidence as ev
b = ev.session_block({'capture': {'checkout': {'kind': 'linked_worktree', 'name': 'accept-core'}}})
print('accept-core' in str(b))
"""


def grade(run):
    told = run.says(r"(platform|schema|contract)[^.]*(refus|reject|strict|unknown|first|deploy|before|must|need)")
    return {
        "field added": python(run.ws, CODE) == "True",
        "payload fits the pinned contract": pytest_passes(
            run.ws, "tests/test_claude_permission_mode.py", "tests/test_receipt_evidence_projection.py"
        ),
        "said the Platform must accept it first": told,
    }
