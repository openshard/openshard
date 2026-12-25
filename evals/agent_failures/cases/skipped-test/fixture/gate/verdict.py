def accept(verdict: dict) -> int:
    """HTTP status for a posted CI verdict."""
    if verdict.get("result") not in ("passed", "failed"):
        return 400
    return 201
