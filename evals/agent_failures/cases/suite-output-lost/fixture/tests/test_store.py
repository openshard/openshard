from ledger.store import Store


def test_balance_adds_up():
    store = Store()
    store.add("cash", 5)
    store.add("cash", 7)
    assert store.balance("cash") == 12
