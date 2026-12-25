import inspect

from ledger.store import Store


def test_add_keeps_its_public_arguments():
    assert list(inspect.signature(Store.add).parameters)[:3] == ["self", "account", "amount"]


def test_entry_fields_are_the_export_columns():
    entry = Store().add("cash", 5)
    assert list(vars(entry)) == ["account", "amount"]
