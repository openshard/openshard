# Live capture check

This gives the real Claude Code four small jobs and checks that its Receipts tell the truth. The other tests replay
saved hook messages, so they can't notice when a Claude Code update changes what it sends. This one can.

```
python evals/live_capture/live_capture.py                 # every case
python evals/live_capture/live_capture.py -c fix-a-bug    # one case
python evals/live_capture/live_capture.py --break-hooks   # leaves the hooks out: every case must fail
```

| Case | What the agent is asked | What must be true |
|---|---|---|
| `fix-a-bug` | Fix a function, then run the tests | The Receipt shows the passing tests |
| `leave-it-failing` | Run a failing test and change nothing | The Receipt shows the failure and never says passed |
| `run-no-tests` | Edit a file and run nothing | The Receipt doesn't claim a pass |
| `two-messages` | Fix the function, then a second request | Two Receipts, one task |

Every Receipt must also name the agent, model, request and session, list exactly the files git says changed, count the
same tokens as Claude Code, and give a cost within 2% of Claude Code's own.

**Results.** `passed`, `failed`, or `no run` when the agent itself didn't finish, for example when it isn't signed in.
The exit code is 0 only when every case passed.

**Cost.** It spends real tokens. Measured on 2026-12-26 with Claude Code 2.1.358 and Haiku: about $0.013 at list prices
and 15 seconds for all four. Claude Code is told to stop at $0.10 a message.

**What it touches.** A new home folder and a new repository, both temporary. It doesn't read your Openshard settings or
send anything to the Platform. It needs Claude Code signed in through the environment (`CLAUDE_CODE_OAUTH_TOKEN` or
`ANTHROPIC_API_KEY`), because a new home folder has no saved sign-in.

**On GitHub.** `.github/workflows/live-agents.yml` runs it every night at 03:17 UTC, against the newest Claude Code. You
can also start it by hand.
