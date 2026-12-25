class Queue:
    def __init__(self) -> None:
        self._items: dict[str, dict] = {}

    def put(self, key: str, item: dict) -> bool:
        if key in self._items:
            return False
        self._items[key] = item
        return True

    def __len__(self) -> int:
        return len(self._items)
