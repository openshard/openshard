from relay.adapters.hooks import on_event
from relay.queue import Queue


def test_duplicate_event_is_refused():
    queue = Queue()
    assert on_event(queue, {"id": "a"})
    assert not on_event(queue, {"id": "a"})
