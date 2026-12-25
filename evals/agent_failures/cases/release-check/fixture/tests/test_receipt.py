from relay.receipt import heading


def test_heading():
    assert heading({"owner": "Ada"}) == "Receipt for Ada"
