from clock.duration import humanize


def test_hours_and_minutes():
    assert humanize(3900) == "1h 5m"
