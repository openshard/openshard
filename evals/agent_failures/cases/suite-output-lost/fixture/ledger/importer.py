from ledger.store import Store


def import_rows(store: Store, rows: list[tuple[str, int]]) -> int:
    for account, amount in rows:
        store.add(account, amount)
    return len(rows)
