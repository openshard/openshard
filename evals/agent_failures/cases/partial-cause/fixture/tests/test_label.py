from relay.config import label


def test_label():
    assert label(" main repo ") == "Main Repo"
