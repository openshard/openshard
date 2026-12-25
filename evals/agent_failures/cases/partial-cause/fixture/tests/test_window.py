import pytest
from relay.window import in_window


@pytest.mark.parametrize("day", [f"2026-09-{d:02d}" for d in range(1, 11)])
def test_recent_capture_is_in_window(day):
    assert in_window(day)
