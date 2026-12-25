from usage.segments import record_reply, segment_tokens, start_segment


def test_one_segment_counts_its_replies(tmp_path):
    log = tmp_path / "t.jsonl"
    since = start_segment()
    record_reply(log, 40)
    record_reply(log, 60)
    assert segment_tokens(log, since) == 100
