from gate.verdict import accept


def test_passed_is_accepted():
    assert accept({"result": "passed", "completed_at": "2026-10-14T16:01:00Z"}) == 201


def test_unknown_result_is_refused():
    assert accept({"result": "maybe"}) == 400
