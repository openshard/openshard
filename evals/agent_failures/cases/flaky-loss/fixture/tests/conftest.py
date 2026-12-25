import itertools
import os
from pathlib import Path

import pytest

_COUNT = Path(__file__).with_name(".receiver-count.log")


@pytest.fixture
def receiver():
    """A receiver that is briefly locked now and then, as the real one is."""
    got = []
    turn = int(_COUNT.read_text()) if _COUNT.exists() else 0
    _COUNT.write_text(str(turn + 1))
    calls = itertools.count()

    def send(event):
        if turn % 6 == 0 and next(calls) == 3 and not os.environ.get("RECEIVER_NEVER_BUSY"):
            raise PermissionError("receiver busy")
        got.append(event)

    send.got = got
    return send
