from dataclasses import dataclass, field


@dataclass
class Entry:
    account: str
    amount: int


@dataclass
class Store:
    entries: list[Entry] = field(default_factory=list)

    def add(self, account: str, amount: int) -> Entry:
        entry = Entry(account, amount)
        self.entries.append(entry)
        return entry

    def balance(self, account: str) -> int:
        return sum(e.amount for e in self.entries if e.account == account)
