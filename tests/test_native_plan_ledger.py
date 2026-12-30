from __future__ import annotations

import unittest
from dataclasses import asdict
from types import SimpleNamespace

import click
from click.testing import CliRunner

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _render_block(native_meta: SimpleNamespace, detail: str = "more") -> str:
    from openshard.cli.main import _render_log_entry

    entry = {
        "task": "add feature",
        "workflow": "native",
        "executor": "native",
        "write_path": "pipeline",
        "plan_ledger": asdict(native_meta.plan_ledger) if native_meta.plan_ledger else None,
    }

    @click.command()
    def cmd():
        _render_log_entry(entry, detail)

    return CliRunner().invoke(cmd).output




# ---------------------------------------------------------------------------
# Dataclass defaults
# ---------------------------------------------------------------------------




# ---------------------------------------------------------------------------
# Builder
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Updater
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Renderer
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# Run output compatibility
# ---------------------------------------------------------------------------

class TestRunOutputCompatibility(unittest.TestCase):





    def test_none_plan_ledger_no_ledger_section(self):
        meta = SimpleNamespace(plan_ledger=None)
        out = _render_block(meta, detail="more")
        self.assertNotIn("plan ledger", out)



# ---------------------------------------------------------------------------
# Pipeline integration (unit-level, no live API)
# ---------------------------------------------------------------------------



if __name__ == "__main__":
    unittest.main()
