from sentry.web import FrameHub


def make_hub():
    calls = []

    def encoder(frame):
        calls.append(frame)
        return f"jpeg:{frame}".encode()

    return FrameHub(encoder=encoder), calls


def test_no_encoding_while_nobody_watches():
    hub, calls = make_hub()
    for i in range(5):
        hub.publish(f"frame{i}")
    assert calls == []


def test_snapshot_is_the_latest_frame_not_the_first():
    hub, calls = make_hub()
    hub.publish("frame0")
    hub.publish("frame1")
    assert hub.latest() == b"jpeg:frame1"
    assert hub.latest() == b"jpeg:frame1"
    assert calls == ["frame1"]  # encoded once, then cached


def test_snapshot_before_any_frame():
    hub, _ = make_hub()
    assert hub.latest() is None


def test_watched_frames_are_encoded_and_streamed():
    hub, calls = make_hub()
    hub.client_joined()
    hub.publish("frame0")
    seq, jpeg = hub.wait_next(0, timeout=0)
    assert jpeg == b"jpeg:frame0"
    hub.publish("frame1")
    assert hub.wait_next(seq, timeout=0)[1] == b"jpeg:frame1"
    assert hub.latest() == b"jpeg:frame1"
    assert calls == ["frame0", "frame1"]  # the snapshot reused the cached JPEG


def test_a_typed_matricula_waits_for_the_detector_loops_answer():
    import threading

    hub, _ = make_hub()
    answers = []
    t = threading.Thread(target=lambda: answers.append(hub.type_identity(3, "A01234567", timeout=5)))
    t.start()
    while not (typed := hub.typed_identities()):
        pass
    assert (typed[0].track_id, typed[0].text) == (3, "A01234567")
    typed[0].answer(True, "ok")
    t.join()
    assert answers == [(True, "ok")]


def test_a_typed_matricula_nobody_answered_is_dropped():
    hub, _ = make_hub()
    assert hub.type_identity(3, "A01234567", timeout=0.01) is None
    assert hub.typed_identities() == []  # it cannot apply after the page said there was no answer


def test_status_says_how_old_it_is():
    hub, _ = make_hub()
    assert hub.status() == {"age": None}  # nothing published yet
    now = [100.0]
    hub._clock = lambda: now[0]
    hub.publish("frame", {"stats": "ok"})
    now[0] = 103.0
    assert hub.status() == {"stats": "ok", "age": 3.0}
