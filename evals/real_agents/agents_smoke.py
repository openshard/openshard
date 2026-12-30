"""Run real coding agents against a stand-in model and check that each session gets one right Receipt.

    python agents_smoke.py goose pi deep-agents grok-build droid --out DIR

Stdlib only. Uses the `openshard` on PATH, a new home folder per agent, and sends nothing anywhere.
"""

# ruff: noqa: E731 -- one small command builder per agent

import argparse
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WIN = os.name == "nt"
PY = "python" if WIN else "python3"
SHELL = (
    "shell",
    "bash",
    "Bash",
    "PowerShell",
    "execute",
    "Execute",
    "run_terminal_command",
    "run_terminal_cmd",
)
WRITE = ("write", "Write", "write_file", "search_replace", "create_file", "Create")
SUB = ("delegate", "task", "Task", "Agent", "spawn_subagent", "subagent", "subagent_spawn")


def text_of(content):
    if isinstance(content, str):
        return content
    return " ".join(str(c.get("text", "")) for c in content or [] if isinstance(c, dict))


class Model(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.log = []


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        model = {"id": "stand-in", "object": "model", "owned_by": "test"}
        if self.path.endswith("/muse-code/models"):
            limit = {"context": 100000, "output": 4000}
            model["metadata"] = {
                "muse-code": {"release_date": "2026-01-01", "is_hidden": False, "limit": limit}
            }
        self._json({"object": "list", "data": [model]})

    def _json(self, doc, code=200):
        body = json.dumps(doc).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        doc = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
        responses = "input" in doc and "messages" not in doc
        msgs = doc["input"] if responses else doc.get("messages", [])
        if isinstance(msgs, str):
            msgs = [{"role": "user", "content": msgs}]
        users = [
            i
            for i, m in enumerate(msgs)
            if m.get("role") == "user" and "CASE" in text_of(m.get("content"))
        ]
        last = users[-1] if users else 0
        ask = text_of(msgs[last].get("content")) if msgs else ""
        # One request per process, so every tool result belongs to it, wherever the agent repeats the request.
        done = sum(
            1
            for m in msgs
            if m.get("role") == "tool" or str(m.get("type", "")).endswith("call_output")
        )
        done += sum(
            1
            for m in msgs
            if isinstance(m.get("content"), list)
            for c in m["content"]
            if isinstance(c, dict) and c.get("type") == "tool_result"
        )
        tools, spaces = {}, {}
        offered = list(doc.get("tools") or [])
        for t in doc.get("tools") or []:
            if t.get("type") == "namespace":  # Muse Code
                offered += t["tools"]
                spaces.update({x["name"]: t["name"] for x in t["tools"]})
        for t in offered:
            if t.get("type") == "namespace":
                continue
            f = t.get("function") or t
            if f.get("name"):
                tools[f["name"]] = (f.get("parameters") or f.get("input_schema") or {}).get(
                    "properties"
                ) or {}
        call = self._next(ask, done, tools) if tools else None
        self.server.log.append(
            {
                "roles": [
                    (m.get("role") or m.get("type"), text_of(m.get("content"))[:60]) for m in msgs
                ][-6:],
                "path": self.path,
                "ask": ask[-300:],
                "done": done,
                "tools": sorted(tools),
                "call": call,
            }
        )
        if "/messages" in self.path:
            return self._anthropic(call, doc)
        if doc.get("stream") is False or (not doc.get("stream") and not responses):
            return self._plain(call, responses)
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        if responses:
            self._responses(call, spaces.get(call[0]) if call else None)
        else:
            self._chat(call)

    @staticmethod
    def _pick(names, tools):
        for n in names:
            for have in tools:
                if have == n or have.endswith("__" + n):
                    return have
        return None

    def _next(self, ask, done, tools):
        def run(cmd):
            name = self._pick(SHELL, tools)
            if not name:
                return None
            args = {"command": cmd}
            if "description" in tools[name]:
                args["description"] = "run a command"
            if "riskLevel" in tools[name]:
                args.update(summary="run a command", riskLevel="low", timeout=60)
            return name, args

        def write(path, body):
            name = self._pick(WRITE, tools)
            if not name:
                return run(f"{PY} -c \"open('{path}','w').write('x=1')\"")
            p, args = tools[name], {}
            args["file_path" if "file_path" in p else "path"] = path
            if "new_string" in p:
                args.update(old_string="", new_string=body)
            else:
                args["content"] = body
            return name, args

        root = (re.search(r"ROOT=(\S+)", ask) or [0, ""])[1]
        at = lambda f: f"{root}/{f}" if root else f
        steps = []
        if "CASE sub" in ask:
            name = self._pick(SUB, tools)
            if name:
                job, args = f"CASE child ROOT={root}", {}
                for key, spec in tools[name].items():
                    if key in ("instructions", "prompt", "task", "objective", "description"):
                        args[key] = job
                    elif key == "subagent_type":
                        args[key] = (spec.get("enum") or ["general-purpose"])[0]
                    elif key in ("command_id", "role"):  # Muse Code requires both
                        args[key] = "child"
                steps = [(name, args)]
        elif "CASE child" in ask:
            steps = [write(at("child.py"), "y = 2\n")]
        elif "CASE slow" in ask:
            steps = [write(at("slow.py"), "s = 1\n"), run(f'{PY} -c "import time; time.sleep(45)"')]
        elif "CASE work" in ask:
            steps = [
                write(at("made.py"), "x = 1\n"),
                run(f"{PY} -m unittest -q"),
                run(f"{PY} -m unittest -q nope"),
            ]
        if (
            done >= len(steps) and "final_output" in tools
        ):  # Goose asks a sub-agent for its answer through this tool
            return "final_output", {k: "done" for k in tools["final_output"]}
        return steps[done] if done < len(steps) else None

    def _send(self, doc, event=None):
        if event:
            self.wfile.write(f"event: {event}\n".encode())
        self.wfile.write(
            b"data: " + (doc if isinstance(doc, bytes) else json.dumps(doc).encode()) + b"\n\n"
        )
        self.wfile.flush()

    def _anthropic(self, call, doc):
        if "count_tokens" in self.path:
            return self._json({"input_tokens": 100})
        block = (
            {
                "type": "tool_use",
                "id": "toolu_" + uuid.uuid4().hex[:12],
                "name": call[0],
                "input": call[1],
            }
            if call
            else {"type": "text", "text": "done"}
        )
        stop, use = "tool_use" if call else "end_turn", {"input_tokens": 100, "output_tokens": 10}
        msg = {
            "id": "msg_" + uuid.uuid4().hex[:12],
            "type": "message",
            "role": "assistant",
            "model": doc.get("model"),
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": use,
        }
        if not doc.get("stream"):
            return self._json({**msg, "content": [block], "stop_reason": stop})
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        ev = lambda kind, **k: self._send({"type": kind, **k}, kind)
        ev("message_start", message=msg)
        ev(
            "content_block_start",
            index=0,
            content_block={**block, "input": {}} if call else {"type": "text", "text": ""},
        )
        ev(
            "content_block_delta",
            index=0,
            delta={"type": "input_json_delta", "partial_json": json.dumps(call[1])}
            if call
            else {"type": "text_delta", "text": "done"},
        )
        ev("content_block_stop", index=0)
        ev("message_delta", delta={"stop_reason": stop, "stop_sequence": None}, usage=use)
        ev("message_stop")

    USAGE = {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}

    def _message(self, call):
        if not call:
            return {"role": "assistant", "content": "done"}
        return {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "index": 0,
                    "id": "call_" + uuid.uuid4().hex[:8],
                    "type": "function",
                    "function": {"name": call[0], "arguments": json.dumps(call[1])},
                }
            ],
        }

    def _plain(self, call, responses):
        self._json(
            {
                "id": "c1",
                "object": "chat.completion",
                "created": 1,
                "model": "stand-in",
                "usage": self.USAGE,
                "choices": [
                    {
                        "index": 0,
                        "message": self._message(call),
                        "finish_reason": "tool_calls" if call else "stop",
                    }
                ],
            }
        )

    def _chat(self, call):
        base = {"id": "c1", "object": "chat.completion.chunk", "created": 1, "model": "stand-in"}
        self._send(
            {**base, "choices": [{"index": 0, "delta": self._message(call), "finish_reason": None}]}
        )
        self._send(
            {
                **base,
                "choices": [
                    {"index": 0, "delta": {}, "finish_reason": "tool_calls" if call else "stop"}
                ],
            }
        )
        self._send({**base, "choices": [], "usage": self.USAGE})
        self._send(b"[DONE]")

    def _responses(self, call, space=None):
        rid = "resp_" + uuid.uuid4().hex
        item = (
            {
                "type": "function_call",
                "id": "fc_1",
                "call_id": "call_" + uuid.uuid4().hex[:8],
                "name": call[0],
                "arguments": json.dumps(call[1]),
                "status": "completed",
                **({"namespace": space} if space else {}),
            }
            if call
            else {
                "type": "message",
                "role": "assistant",
                "id": "msg_1",
                "status": "completed",
                "content": [{"type": "output_text", "text": "done", "annotations": []}],
            }
        )
        shell = {
            "id": rid,
            "object": "response",
            "created_at": 1,
            "model": "stand-in",
            "status": "in_progress",
            "output": [],
            "parallel_tool_calls": False,
            "tool_choice": "auto",
            "tools": [],
        }
        usage = {
            "input_tokens": 100,
            "input_tokens_details": {"cached_tokens": 40},
            "output_tokens": 10,
            "output_tokens_details": {"reasoning_tokens": 0},
            "total_tokens": 110,
        }
        n = 0

        def ev(kind, **k):
            nonlocal n
            self._send({"type": kind, "sequence_number": n, **k}, kind)
            n += 1

        ev("response.created", response=shell)
        ev(
            "response.output_item.added",
            output_index=0,
            item={
                **item,
                "status": "in_progress",
                **({"arguments": ""} if call else {"content": []}),
            },
        )
        if call:
            ev(
                "response.function_call_arguments.delta",
                output_index=0,
                item_id="fc_1",
                delta=item["arguments"],
            )
            ev(
                "response.function_call_arguments.done",
                output_index=0,
                item_id="fc_1",
                arguments=item["arguments"],
            )
        else:
            ev(
                "response.content_part.added",
                output_index=0,
                content_index=0,
                item_id="msg_1",
                part={"type": "output_text", "text": "", "annotations": []},
            )
            ev(
                "response.output_text.delta",
                output_index=0,
                content_index=0,
                item_id="msg_1",
                delta="done",
                logprobs=[],
            )
            ev(
                "response.output_text.done",
                output_index=0,
                content_index=0,
                item_id="msg_1",
                text="done",
                logprobs=[],
            )
        ev("response.output_item.done", output_index=0, item=item)
        ev(
            "response.completed",
            response={**shell, "status": "completed", "output": [item], "usage": usage},
        )


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def sh(args, cwd, env, timeout=60):
    p = subprocess.run(
        args,
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        stdin=subprocess.DEVNULL,
    )
    return p.returncode, p.stdout + p.stderr


def prepare(agent, out, port):
    root = out / agent
    home, ws = root / "home", root / "ws"
    ws.mkdir(parents=True)
    home.mkdir()
    env = {
        k: v
        for k, v in os.environ.items()
        if not re.match(
            r"OPENSHARD_|CLAUDE|GOOSE|GROK|PI_|DEEPAGENTS|LANGSMITH|XAI_|OPENAI_|ANTHROPIC_|FACTORY_|DROID_", k
        )
    }
    env.update(
        HOME=str(home),
        USERPROFILE=str(home),
        OPENSHARD_HOME=str(home / ".openshard"),
        OPENSHARD_CAPTURE_PORT=str(free_port()),
        DO_NOT_TRACK="1",
        APPDATA=str(home / "AppData/Roaming"),
        LOCALAPPDATA=str(home / "AppData/Local"),
        XDG_CONFIG_HOME=str(home / ".config"),
        NO_PROXY="127.0.0.1,localhost",
        no_proxy="127.0.0.1,localhost",
        PYTHONIOENCODING="utf-8",
    )
    (ws / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    (ws / "test_calc.py").write_text(
        "import unittest\nfrom calc import add\n\n\nclass T(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n"
    )
    (ws / ".gitignore").write_text("__pycache__/\n.openshard/\n")
    git = [
        "git",
        "-c",
        "user.name=Dev",
        "-c",
        "user.email=dev@example.invalid",
        "-c",
        "core.autocrlf=false",
    ]
    for a in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-qm", "Start"]):
        assert sh([*git, *a], ws, env)[0] == 0
    url = f"http://127.0.0.1:{port}/v1"
    if agent == "claude":
        (home / ".claude.json").write_text(
            json.dumps(
                {
                    "hasCompletedOnboarding": True,
                    "projects": {
                        ws.as_posix(): {"hasTrustDialogAccepted": True},
                        str(ws): {"hasTrustDialogAccepted": True},
                    },
                }
            )
        )
        env.update(
            ANTHROPIC_BASE_URL=f"http://127.0.0.1:{port}",
            ANTHROPIC_API_KEY="x",
            CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
            DISABLE_AUTOUPDATER="1",
        )
        cmd = lambda p: [
            "claude",
            "-p",
            p,
            "--model",
            "haiku",
            "--permission-mode",
            "acceptEdits",
            "--allowedTools",
            "Bash,PowerShell,Write,Task,Agent",
            "--strict-mcp-config",
        ]
    elif agent == "goose":
        env.update(
            GOOSE_PROVIDER="openai",
            GOOSE_MODEL="stand-in",
            OPENAI_API_KEY="x",
            OPENAI_HOST=f"http://127.0.0.1:{port}",
            GOOSE_DISABLE_KEYRING="1",
            GOOSE_MODE="auto",
            GOOSE_TELEMETRY_ENABLED="false",
        )
        cmd = lambda p: ["goose", "run", "--with-builtin", "developer", "-t", p]
    elif agent == "pi":
        (home / ".pi/agent").mkdir(parents=True)
        (home / ".pi/agent/models.json").write_text(
            json.dumps(
                {
                    "providers": {
                        "standin": {
                            "baseUrl": url,
                            "api": "openai-completions",
                            "apiKey": "x",
                            "models": [
                                {
                                    "id": "stand-in",
                                    "contextWindow": 100000,
                                    "maxTokens": 4000,
                                    "cost": {
                                        "input": 1,
                                        "output": 5,
                                        "cacheRead": 0,
                                        "cacheWrite": 0,
                                    },
                                }
                            ],
                        }
                    }
                }
            )
        )
        env.update(PI_OFFLINE="1", PI_SKIP_VERSION_CHECK="1")
        cmd = lambda p: ["pi", "-p", "--approve", "--model", "standin/stand-in", p]
    elif agent == "deep-agents":
        env.update(OPENAI_API_KEY="x", OPENAI_BASE_URL=url)
        cmd = lambda p: [
            "dcode",
            "-n",
            p,
            "--model",
            "openai:stand-in",
            "--trust-project-hooks",
            "--no-mcp",
            "--no-tracing",
            "--shell-allow-list",
            "all",
        ]
    elif agent == "droid":
        (home / ".factory").mkdir()
        model = {
            "model": "stand-in",
            "displayName": "stand-in",
            "baseUrl": url,
            "apiKey": "x",
            "provider": "generic-chat-completion-api",
            "maxOutputTokens": 4000,
        }
        (home / ".factory/settings.json").write_text(json.dumps({"customModels": [model]}))
        cmd = lambda p: [
            "droid",
            "exec",
            "--no-telemetry",
            "--no-cloud-sync",
            "--auto",
            "medium",
            "-m",
            "custom:stand-in",
            p,
        ]
    elif agent == "muse-code":
        (home / ".config/muse").mkdir(parents=True)
        (home / ".config/muse/settings.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "provider": "meta",
                    "model": "stand-in",
                    "endpoint_transport": {"base_url": url, "auth": "bearer"},
                    "telemetry": {"enabled": False},
                }
            )
        )
        (home / ".config/muse/auth.json").write_text(
            json.dumps({"schema_version": 1, "providers": {"meta": {"api_key": "x"}}})
        )
        cmd = lambda p: ["muse", "exec", "--trust-workspace", "--approval-mode", "never", p]
    else:
        (home / ".grok").mkdir()
        (home / ".grok/config.toml").write_text(
            f'[models]\ndefault = "stand-in"\n\n[model.stand-in]\nmodel = "stand-in"\nbase_url = "{url}"\napi_key = "x"\ncontext_window = 100000\n\n[cli]\nauto_update = false\n'
        )
        env.update(XAI_API_KEY="x", GROK_TELEMETRY_ENABLED="false")
        cmd = lambda p: [
            "grok",
            "-p",
            p,
            "-m",
            "stand-in",
            "--always-approve",
            "--trust",
            "--no-memory",
        ]
    return root, ws, env, cmd


def start(cmd, ws, env, log, kill_after=None):
    exe = shutil.which(cmd[0]) or cmd[0]
    flags = (
        {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        if WIN
        else {"start_new_session": True}
    )
    with open(log, "w", encoding="utf-8", errors="replace") as f:
        p = subprocess.Popen(
            [exe, *cmd[1:]],
            cwd=ws,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=f,
            stderr=subprocess.STDOUT,
            **flags,
        )
        if kill_after:
            end = time.time() + 40
            while time.time() < end and p.poll() is None and not kill_after():
                time.sleep(0.2)
            time.sleep(1)
            if p.poll() is None:
                if WIN:
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True
                    )
                else:
                    os.killpg(p.pid, signal.SIGKILL)
        try:
            return p.wait(40)
        except subprocess.TimeoutExpired:
            if WIN:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
            else:
                os.killpg(p.pid, signal.SIGKILL)
            return "timeout"


def rows(ws):
    f = ws / ".openshard/runs.jsonl"
    return (
        [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x.strip()]
        if f.exists()
        else []
    )


def wait_rows(ws, n, secs=20):
    end = time.time() + secs
    while time.time() < end:
        r = rows(ws)
        if len(r) >= n and all(
            (x.get("capture") or {}).get("status") not in (None, "in_progress", "active") for x in r
        ):
            return r
        time.sleep(0.3)
    return rows(ws)


def brief(r):
    v = r.get("verification") or {}
    return {
        "agent": r.get("executor") or r.get("agent"),
        "model": r.get("execution_model"),
        "status": (r.get("capture") or {}).get("status"),
        "files": sorted(
            f.get("path", f) if isinstance(f, dict) else f
            for f in (r.get("files_detail") or r.get("files") or [])
        ),
        "checks": [
            (c.get("command") or c.get("name"), c.get("status")) for c in v.get("checks") or []
        ],
        "tokens": (r.get("prompt_tokens"), r.get("completion_tokens")),
        "cost": r.get("estimated_cost"),
        "task": (r.get("task") or "")[:30],
    }


def one(agent, out):
    server = Model()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    root, ws, env, cmd = prepare(agent, out, server.server_address[1])
    res = {"agent": agent, "platform": sys.platform, "found": shutil.which(cmd("")[0])}
    code, said = sh(
        ["openshard", "capture", "install", agent, *(["--global"] if agent == "claude" else [])],
        ws,
        env,
    )
    res["install"] = code
    if code:
        res["install_said"] = said[-600:]
    # Deep Agents Code's file tools refuse a path with a drive letter.
    at = f"ROOT={ws.as_posix().removeprefix(ws.drive) if agent == 'deep-agents' else ws.as_posix()}"
    res["work_exit"] = start(cmd(f"CASE work {at}"), ws, env, root / "work.log")
    r = wait_rows(ws, 1)
    res["work"] = [brief(x) for x in r]
    n = len(r)
    res["sub_exit"] = start(cmd(f"CASE sub {at}"), ws, env, root / "sub.log")
    r = wait_rows(ws, n + 1)
    res["sub"] = [brief(x) for x in r[n:]]
    n = len(r)
    res["killed_exit"] = start(
        cmd(f"CASE slow {at}"),
        ws,
        env,
        root / "killed.log",
        kill_after=lambda: any("time.sleep(45)" in json.dumps(x["call"]) for x in server.log),
    )
    r = wait_rows(ws, n + 1, 8)
    res["killed"] = [brief(x) for x in r[n:]]
    n = len(r)
    res["after_exit"] = start(cmd(f"CASE work {at}"), ws, env, root / "after.log")
    r = wait_rows(ws, n + 1)
    res["after_killed"] = [brief(x) for x in r[n:]]
    res["last"] = sh(["openshard", "last"], ws, env)[1][:900]
    res["status"] = sh(["openshard", "capture", "status"], ws, env)[1][-500:]
    sh(["openshard", "capture", "stop"], ws, env)
    (root / "model.json").write_text(json.dumps(server.log, indent=1))
    (root / "rows.json").write_text(json.dumps(rows(ws), indent=1))
    server.shutdown()
    (root / "result.json").write_text(json.dumps(res, indent=1))
    return res


PASSED, FAILED = ["passed", "failed"], ["failed"]


def problems(r):
    """What is wrong with one agent's Receipts, in words. Empty when everything is right."""
    if "error" in r:
        return [r["error"]]
    bad = []

    def check(ok, what):
        if not ok:
            bad.append(what)

    check(r["install"] == 0, "capture install failed")
    for step in ("work", "after_killed"):
        got = r[step]
        check(len(got) == 1, f"{step}: {len(got)} Receipts, wanted 1")
        for x in got[:1]:
            check(x["status"] in ("ended", "turn_completed"), f"{step}: left {x['status']}")
            check(
                x["model"] and "stand-in" in x["model"] or "haiku" in str(x["model"]),
                f"{step}: model {x['model']}",
            )
            check("made.py" in x["files"], f"{step}: made.py missing")
            check(
                [c[1] for c in x["checks"]] == ["passed", "failed"], f"{step}: checks {x['checks']}"
            )
    check(
        r["agent"] in ("pi", "droid") or any("child.py" in x["files"] for x in r["sub"]),
        "sub-agent: child.py missing",
    )
    check(len(r["killed"]) == 1, f"killed: {len(r['killed'])} Receipts, wanted 1")
    check(all(x["status"] == "in_progress" for x in r["killed"]), "killed: shown as finished")
    return bad


def main():
    p = argparse.ArgumentParser()
    p.add_argument("agents", nargs="+")
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    shutil.rmtree(a.out, ignore_errors=True)
    a.out.mkdir(parents=True)

    def safe(x):
        try:
            return one(x, a.out.resolve())
        except Exception as e:
            return {"agent": x, "error": repr(e)}

    with ThreadPoolExecutor(3) as ex:
        res = list(ex.map(safe, a.agents))
    for r in res:
        r["problems"] = problems(r)
        print("=" * 30, r["agent"], "FAILED" if r["problems"] else "passed")
        for k, v in r.items():
            if k in ("work", "sub", "killed", "after_killed"):
                print(f"  {k}: {len(v)} Receipt(s)")
                [print("     ", json.dumps(x)) for x in v]
            elif k != "last":
                print(f"  {k}: {v}")
    (a.out / "results.json").write_text(json.dumps(res, indent=1))
    sys.exit(any(r["problems"] for r in res))


if __name__ == "__main__":
    main()
