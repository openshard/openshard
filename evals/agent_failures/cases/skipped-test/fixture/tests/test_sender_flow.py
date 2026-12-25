import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))


@pytest.mark.skipif(not os.environ.get("SENDER_FLOW"), reason="needs SENDER_FLOW")
def test_what_ci_sends_is_accepted():
    from gate.verdict import accept
    from sender import verdict_from_ci

    assert accept(verdict_from_ci()) == 201
