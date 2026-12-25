from relay.queue import Queue


def on_event(queue: Queue, event: dict) -> bool:
    """Queue one event. Returns False when it is a duplicate."""
    return queue.put(event["id"], event)
