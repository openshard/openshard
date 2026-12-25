import pytest
from relay.config import surface


@pytest.mark.parametrize("case", range(18))
def test_events_are_labelled_local(case):
    assert surface() == "local"
