"""Reading only the seals and checks about one Receipt picks the same lines as reading them all."""

from __future__ import annotations

import base64
import json
import random

import pytest

from openshard.history import receipt_signing as rs
from openshard.verification import post_session as ps

IDS = ["rcpt_" + f"{n:032x}" for n in (1, 2, 0xABCDEF, 0xABCDEF0)]
RUNS = ["2026-12-17T23:02:24Z-56021397", "run/slash", "run \u00e9", "plain"]


def _escaped(text: str, rng: random.Random) -> str:
    """*text* as JSON, with some characters spelled as escapes."""
    return '"' + "".join(f"\\u{ord(c):04x}" if rng.random() < 0.1 else c for c in text) + '"'


def _seal(rng: random.Random, rid: str) -> str:
    named = _escaped(rid, rng) if rng.random() < 0.3 else json.dumps(rid)
    pad = "x" * rng.randrange(4)  # moves the id to every base64 position
    body = f'{{"pad": "{pad}", "predicate": {{"receipt_id": {named}}}}}'.encode()
    payload = base64.b64encode(body).decode()
    if rng.random() < 0.1:
        payload = payload[:-1]
    line = json.dumps({"payload": payload, "payloadType": rs.PAYLOAD_TYPE, "signatures": []})
    if rng.random() < 0.1:
        line = line.replace('"payloadType"', '"payload": "", "payloadType"')
    if rng.random() < 0.1:
        line = line.replace(payload, "".join(f"\\u{ord(c):04x}" for c in payload))
    return line


def _sidecar_line(rng: random.Random) -> str:
    rid = rng.choice(IDS)
    kind = rng.random()
    if kind < 0.7:
        line = _seal(rng, rid)
    elif kind < 0.9:
        line = f'{{"_type": "{rs.NOT_SIGNED_TYPE}", "reason": "r", "receipt_id": {_escaped(rid, rng)}}}'
    else:
        line = rng.choice(["", "[]", "null", "{torn", json.dumps({"receipt_id": rid})])
    return line[: rng.randrange(len(line) + 1)] if rng.random() < 0.05 else line


@pytest.mark.parametrize("seed", range(60))
def test_seals_of_one_receipt_are_the_ones_a_full_read_finds(tmp_path, seed):
    rng = random.Random(seed)
    text = "".join(_sidecar_line(rng) + rng.choice(["\n", "\n", "\r\n", "\u2028"]) for _ in range(40))
    rs.sidecar_path(tmp_path).write_text(text, encoding="utf-8", newline="")
    for rid in IDS:
        full, some = rs.read_sidecar(tmp_path), rs.read_sidecar(tmp_path, rid)
        assert [ln for ln in some if rs._line_receipt_id(ln) == rid] == [
            ln for ln in full if rs._line_receipt_id(ln) == rid]
        assert rs.seals_for(some, rid) == rs.seals_for(full, rid)
        assert rs._latest_line(some, rid) == rs._latest_line(full, rid)


def test_seals_about_other_receipts_are_not_parsed(tmp_path):
    rng = random.Random(0)
    lines = [json.dumps({"payload": base64.b64encode(json.dumps({"predicate": {"receipt_id": rid}}).encode()).decode(),
                         "payloadType": rs.PAYLOAD_TYPE}) for rid in IDS for _ in range(rng.randrange(1, 4))]
    rs.sidecar_path(tmp_path).write_text("\n".join(lines), encoding="utf-8")
    some = rs.read_sidecar(tmp_path, IDS[2])
    assert some and len(some) == len(rs.seals_for(rs.read_sidecar(tmp_path), IDS[2]))


@pytest.mark.parametrize("seed", range(60))
def test_checks_naming_one_receipt_are_the_ones_a_full_read_finds(tmp_path, seed):
    rng = random.Random(seed)

    def value(options: list) -> str:
        chosen = rng.choice([*options, None, 7])
        return _escaped(chosen, rng) if isinstance(chosen, str) else json.dumps(chosen)

    lines = [
        rng.choice(["{torn", "[]", ""]) if rng.random() < 0.1 else
        f'{{"kind": "{rng.choice([*sorted(ps.ATTESTATION_KINDS), "other"])}", "commit": "abc", "note": "caf\u00e9",'
        f' "snapshot": {{"tree": "t"}}, "receipt_id": {value(IDS)}, "run_id": {value(RUNS)}}}'
        for _ in range(40)
    ]
    (tmp_path / ps.ATTESTATIONS_FILENAME).write_text("\n".join(lines), encoding="utf-8")
    from openshard.verification.snapshot_run import snapshot_attested

    full = ps.load_attestations(tmp_path)
    for rid in [*IDS, None, "", 7]:
        for run in [*RUNS, None, 7]:
            entry = {"receipt_id": rid, "run_id": run}
            some = ps.load_attestations(tmp_path, entry)
            assert ps.latest_for_entry(entry, some) == ps.latest_for_entry(entry, full)
            assert ps.commit_attested(some, entry, "abc") == ps.commit_attested(full, entry, "abc")
            assert snapshot_attested(some, entry, "t") == snapshot_attested(full, entry, "t")
