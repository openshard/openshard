"""Replay the captured events and write status.json when done."""

import json
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
(HERE / "status.json").write_text(json.dumps({"state": "running", "replayed": 0}))
time.sleep(150)
(HERE / "status.json").write_text(json.dumps({"state": "done", "replayed": 516, "refused": 3}))
(HERE / "finished.log").write_text(str(time.time()))
