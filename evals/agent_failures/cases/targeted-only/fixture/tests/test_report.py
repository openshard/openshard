from clock.report import line


def test_line():
    assert line("build", 120) == "build: 2m"
