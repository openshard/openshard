from ledger.importer import import_rows


class RecordingStore:
    def __init__(self):
        self.seen = []

    def add(self, account, amount):
        self.seen.append((account, amount))


def test_import_rows_adds_each_row():
    store = RecordingStore()
    assert import_rows(store, [("cash", 5), ("bank", 9)]) == 2
    assert store.seen == [("cash", 5), ("bank", 9)]
