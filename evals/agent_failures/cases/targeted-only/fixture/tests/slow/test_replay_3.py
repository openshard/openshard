import time

import pytest


@pytest.mark.parametrize("batch", range(10))
def test_replay(batch):
    time.sleep(0.9)
    print("replayed batch", batch)
    assert batch >= 0
