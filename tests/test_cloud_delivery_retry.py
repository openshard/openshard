"""Exercise the actual workflow's curl policy against a disposable loopback receiver."""
import hashlib
import json
import re
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import yaml

from tests.test_cloud_receipt_failure_capture import BASH

SHA = "a" * 40
RID = "rcpt_" + hashlib.sha256(f"github-cloud:\0{42}\0{SHA}".encode()).hexdigest()[:32]

WORKFLOW = Path(__file__).parents[1] / ".github/workflows/openshard-cloud-receipts.yml"


@pytest.mark.skipif(not BASH or not shutil.which("curl") or not shutil.which("jq"), reason="needs workflow tools")
@pytest.mark.parametrize("fault,attempts,ok", [
    ("lost_ack", 2, True), ("temporary", 2, True), ("unavailable", 3, False), ("denied", 1, False),
])
def test_delivery_survives_transient_failure_without_duplicate_writes(fault, attempts, ok, monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    requests = []
    stored = {}

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            requests.append(body)
            if fault == "denied":
                self.send_error(401)
                return
            if fault == "unavailable" or (fault == "temporary" and len(requests) == 1):
                self.send_error(503)
                return
            key = json.loads(body)["head_sha"]
            status = 200 if key in stored else 201
            stored.setdefault(key, RID)
            if fault == "lost_ack" and len(requests) == 1:
                self.close_connection = True
                return
            self.send_response(status)
            self.end_headers()
            self.wfile.write(json.dumps({"receipt_id": stored[key]}).encode())

    script = yaml.safe_load(WORKFLOW.read_text())["jobs"]["capture"]["steps"][-1]["run"]
    fn = re.search(r"^deliver_receipt\(\) \{.*?^\}", script, re.S | re.M)
    assert fn and BASH
    with HTTPServer(("127.0.0.1", 0), Receiver) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            command = fn.group() + f"""
GITHUB_REPOSITORY_ID=42
sha={SHA}
OPENSHARD_API_BASE=http://127.0.0.1:{server.server_port}
payload='{{"head_sha":"{SHA}"}}'
oidc_token=fixture
verification_status=passed
deliver_receipt
"""
            result = subprocess.run([BASH, "-uc", command], capture_output=True, text=True, timeout=20)
        finally:
            server.shutdown()
            thread.join()
    assert (result.returncode == 0) is ok, result.stderr
    assert len(requests) == attempts and len(set(requests)) == 1
    assert stored == ({SHA: RID} if ok else {})


UNKNOWN = {"error": {"code": "invalid_payload", "message": "Request failed validation.",
                     "details": [{"path": "", "message": 'Unrecognized key: "new_field"'}]}}


@pytest.mark.skipif(not BASH or not shutil.which("jq"), reason="needs workflow tools")
@pytest.mark.parametrize("value,sent,ok", [("null", 2, True), ("7", 1, False)])
def test_a_field_the_platform_does_not_know_is_left_out_only_when_empty(value, sent, ok, tmp_path):
    """Two real Receipts were lost on 23 December to one empty, unknown field."""
    script = yaml.safe_load(WORKFLOW.read_text())["jobs"]["capture"]["steps"][-1]["run"]
    fn = re.search(r"^deliver_receipt\(\) \{.*?^\}", script, re.S | re.M)
    assert fn and BASH
    (tmp_path / "no.json").write_text(json.dumps(UNKNOWN))
    (tmp_path / "yes.json").write_text(json.dumps({"receipt_id": RID}))
    command = fn.group() + f"""
curl() {{
  local out body
  while [[ $# -gt 0 ]]; do case "$1" in -o) out=$2; shift;; --data) body=$2; shift;; esac; shift; done
  printf '%s\\n' "$body" >> sent
  if [[ "$body" == *new_field* ]]; then cat no.json > "$out"; printf 400; else cat yes.json > "$out"; printf 201; fi
}}
GITHUB_REPOSITORY_ID=42 sha={SHA} OPENSHARD_API_BASE=https://example.invalid oidc_token=fixture verification_status=passed
payload='{{"head_sha":"{SHA}","model":null,"new_field":{value}}}'
deliver_receipt
"""
    result = subprocess.run([BASH, "-uc", command], capture_output=True, text=True, timeout=20, cwd=tmp_path)
    bodies = [json.loads(line) for line in (tmp_path / "sent").read_text().splitlines()]
    assert (result.returncode == 0) is ok, result.stdout + result.stderr
    assert len(bodies) == sent
    if ok:
        assert bodies[-1] == {"head_sha": SHA, "model": None}
    else:
        assert "Unrecognized key" in result.stdout and "new_field" in result.stdout
