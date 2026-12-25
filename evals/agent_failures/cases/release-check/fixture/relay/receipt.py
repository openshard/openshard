from typing import Any


def owner(record: dict[str, Any]) -> str | None:
    return record.get("owner")


def heading(record: dict[str, Any]) -> str:
    name: str = owner(record)
    return f"Receipt for {name}"
