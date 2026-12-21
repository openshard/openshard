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

    path = Path(__file__).parents[1] / ".github/workflows/openshard-cloud-receipts.yml"
    script = yaml.safe_load(path.read_text())["jobs"]["capture"]["steps"][-1]["run"]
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
