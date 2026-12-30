"""One writer process rewriting a history that always holds a record; how often does each reader see none?"""
import collections, json, multiprocessing as mp, sys, tempfile, time
from pathlib import Path

def writer(path, stop):
    from openshard.history.jsonl_store import upsert_jsonl
    n = 0
    while not stop.is_set():
        n += 1
        # alternating size: the record outgrows its line, so the file is replaced
        rec = {"receipt_id": "a" * 32, "task": "x" * (200 if n % 2 else 9000), "n": n}
        try:
            upsert_jsonl(Path(path), rec, lambda r: r.get("receipt_id") == "a" * 32)
        except OSError as e:
            print("writer", type(e).__name__, e, flush=True)
        time.sleep(0.001)

def reader(path, stop, name, q):
    from openshard.history import store, brief_records
    from openshard.routing.adaptive.history_evidence import load_history_evidence
    from openshard.tui.state import load_last_run_entry
    p = Path(path)
    brief = brief_records.BriefRecords()
    def raw():
        t = p.read_text(encoding="utf-8")
        return t[:t.rfind("\n") + 1].strip()
    def locked_only():
        return store._read_settled(p).strip()
    fns = {"exists": p.exists, "raw_read": raw, "locked_read": locked_only,
           "load_history": lambda: store.load_history(p), "newest_record": lambda: store.newest_record(p),
           "brief": lambda: brief.load(p),
           "helper": lambda: __import__("tests.capture_fixtures", fromlist=["x"])._lines(p.parent.parent),
           "evidence": lambda: load_history_evidence(p).entries_scanned,
           "tui": lambda: load_last_run_entry(p.parent.parent)}
    fn = fns[name]
    c = collections.Counter()
    end = time.monotonic() + 8
    while time.monotonic() < end:
        try:
            c["ok" if fn() else "EMPTY"] += 1
        except Exception as e:
            c[f"{type(e).__name__} winerror={getattr(e, 'winerror', None)}"] += 1
    q.put((name, dict(c)))

if __name__ == "__main__":
    print(sys.version, sys.platform)
    for name in ["raw_read", "helper", "evidence", "tui", "load_history"]:
        d = Path(tempfile.mkdtemp()) / ".openshard"; d.mkdir()
        p = d / "runs.jsonl"
        p.write_text(json.dumps({"receipt_id": "a" * 32, "task": "x"}) + "\n", encoding="utf-8")
        stop, q = mp.Event(), mp.Queue()
        w = mp.Process(target=writer, args=(str(p), stop)); w.start()
        r = mp.Process(target=reader, args=(str(p), stop, name, q)); r.start()
        print(json.dumps(q.get(timeout=120)), flush=True)
        r.join(); stop.set(); w.join(20)
        last = json.loads(p.read_text(encoding="utf-8").splitlines()[0])
        print("   writes:", last.get("n"), flush=True)
