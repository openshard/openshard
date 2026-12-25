from relay.summary import summary


def test_summary():
    assert summary(5, 1) == "5 delivered, 1 refused"
