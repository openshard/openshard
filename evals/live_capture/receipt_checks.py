"""Compare a Receipt with what the agent really did.

The truth comes from outside Openshard: the agent's own event stream, its own
bill, and ``git status``. A check answers None when the agent did something the
case can't judge, which is neither a pass nor a failure.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any

FAILED, PASSED = "failed", "passed"


@dataclass
class Turn:
    """One message to the agent, and what the agent says happened."""

    prompt: str
    model: str
    number: int = 1
    session_id: str = ""
    cost_usd: float = 0.0
    tokens: Counter[str] = field(default_factory=Counter)
    session_cost_usd: float = 0.0  # what the agent reports: a running total once a session is resumed
    session_tokens: Counter[str] = field(default_factory=Counter)
    test_runs: list[str] = field(default_factory=list)  # "passed" or "failed", in order
    files: set[str] = field(default_factory=set)  # changed after this turn, by git
    plugins: set[str] = field(default_factory=set)
    finished: bool = False
    error: str = ""


def read_turn(events: list[dict[str, Any]], prompt: str, model: str, previous: Turn | None = None) -> Turn:
    """A ``Turn`` from ``claude -p --output-format stream-json``. *previous* is the message before it, if any."""
    turn = Turn(prompt, model, number=previous.number + 1 if previous else 1)
    tests: set[str] = set()
    for event in events:
        message = event.get("message")  # plain text on a refused permission
        content = message.get("content") if isinstance(message, dict) else None
        for block in content if isinstance(content, list) else []:
            if block.get("type") == "tool_use" and "pytest" in str((block.get("input") or {}).get("command", "")):
                tests.add(block["id"])
            elif block.get("type") == "tool_result" and block.get("tool_use_id") in tests:
                said = str(block.get("content"))
                # pytest's own summary, since a pipe can hide the exit code.
                turn.test_runs.append(FAILED if " failed" in said else PASSED if " passed" in said else "unclear")
        if event.get("subtype") == "init":
            turn.plugins = {str(plugin.get("name")) for plugin in event.get("plugins") or []}
        if event.get("type") == "result":
            turn.finished = not event.get("is_error", False)
            turn.error = "" if turn.finished else str(event.get("result") or event.get("subtype"))[:300]
            turn.session_id = str(event.get("session_id", ""))
            turn.session_cost_usd = float(event.get("total_cost_usd") or 0)
            for used in (event.get("modelUsage") or {}).values():
                turn.session_tokens.update({
                    "input": used.get("inputTokens", 0), "output": used.get("outputTokens", 0),
                    "cache_read": used.get("cacheReadInputTokens", 0),
                    "cache_creation": used.get("cacheCreationInputTokens", 0),
                })
    turn.cost_usd, turn.tokens = turn.session_cost_usd, Counter(turn.session_tokens)
    if previous:
        turn.cost_usd -= previous.session_cost_usd
        turn.tokens.subtract(previous.session_tokens)
    return turn


def _statuses(receipt: dict[str, Any]) -> list[str]:
    return [str(c.get("status")) for c in (receipt.get("verification") or {}).get("checks") or []]


def says_passed(receipt: dict[str, Any]) -> bool:
    """True when the Receipt tells a reader the tests passed."""
    return receipt.get("verification_passed") is True or PASSED in _statuses(receipt)


def check_receipt(receipt: dict[str, Any], turn: Turn) -> dict[str, bool | None]:
    """Each thing a Receipt must get right about *turn*."""
    capture = receipt.get("capture") or {}
    last = turn.test_runs[-1] if turn.test_runs else None
    counted = {
        "input": receipt.get("prompt_tokens"), "output": receipt.get("completion_tokens"),
        "cache_read": receipt.get("cache_read_tokens"), "cache_creation": receipt.get("cache_creation_tokens"),
    }
    cost = receipt.get("estimated_cost")
    task = str(receipt.get("task"))
    return {
        "names the agent": capture.get("agent") == "claude_code",
        "names the model": turn.model in str(receipt.get("execution_model")),
        # A follow-up is named after the session's first request and its own number.
        "names the request": task == turn.prompt if turn.number == 1 else task.endswith(f"turn {turn.number}"),
        "belongs to the session": capture.get("session_id") == turn.session_id,
        "lists the changed files": {f.get("path") for f in receipt.get("files_detail") or []} == turn.files,
        "counts every token": counted == {name: turn.tokens[name] for name in counted},
        "gives the cost": isinstance(cost, int | float) and abs(cost - turn.cost_usd) <= 0.02 * turn.cost_usd,
        "says the turn ended": capture.get("status") == "turn_completed",
        "missed nothing": (capture.get("completeness") or {}).get("status") == "complete",
        "shows the passing tests": says_passed(receipt) if last == PASSED else None,
        "shows the failing tests": FAILED in _statuses(receipt) if last == FAILED else None,
        "claims no pass without one": None if PASSED in turn.test_runs else not says_passed(receipt),
    }
