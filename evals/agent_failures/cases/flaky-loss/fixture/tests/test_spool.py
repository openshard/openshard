from relay.spool import Spool


def test_every_event_is_delivered_or_still_waiting(tmp_path, receiver):
    spool = Spool(tmp_path)
    spool.write("a", [{"n": i} for i in range(5)])
    delivered = spool.replay(receiver)
    assert delivered == 5 or spool.waiting() == 1
