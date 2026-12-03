from sentry.association import Box, Person
from sentry.credentials import TextRead
from sentry.ocr import CredentialReader


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def reader(**kw):
    clock = Clock()
    return CredentialReader(interval=1.0, engine_factory=lambda: None, clock=clock, log=lambda m: None, **kw), clock


CARD = TextRead("A01234567", Box(10, 10, 50, 20))
ALICE = Person(1, Box(0, 0, 100, 300))


def test_submissions_are_rate_limited():
    r, clock = reader()
    assert r.due()
    r.submit("frame", [ALICE])
    assert not r.due()            # a frame is waiting
    r.run_once(lambda f: [])
    assert not r.due()            # less than 1 s since the last submit
    clock.t = 1.0
    assert r.due()


def test_only_the_newest_frame_is_read():
    r, _ = reader()
    seen = []
    r.submit("old", [ALICE])
    r.submit("new", [ALICE])
    r.run_once(lambda f: seen.append(f) or [CARD])
    assert seen == ["new"]
    assert not r.run_once(lambda f: [])   # nothing left


def test_results_come_with_the_people_of_that_frame():
    r, _ = reader()
    r.submit("frame", [ALICE])
    r.run_once(lambda f: [CARD])
    assert r.results() == [([TextRead(CARD.text, CARD.box, local=CARD.box)], [ALICE])]
    assert r.results() == []


def test_an_ocr_error_does_not_stop_the_reader():
    r, _ = reader()

    def broken(frame):
        raise RuntimeError("bad image")

    r.submit("frame", [ALICE])
    assert r.run_once(broken)
    assert r.results() == [([], [ALICE])]


def test_a_job_fetches_the_image_and_maps_its_text_back_to_the_frame():
    r, _ = reader()

    def still():
        return "still", lambda b: Box(b.x1 / 2, b.y1 / 2, b.x2 / 2, b.y2 / 2)

    seen = []
    r.submit_job(still, [ALICE])
    r.run_once(lambda img: seen.append(img) or [TextRead("A01234567", Box(20, 20, 100, 40))])
    assert seen == ["still"]
    # The box in the stream, and the box in the image that was read.
    assert r.results() == [([TextRead("A01234567", Box(10, 10, 50, 20), local=Box(20, 20, 100, 40))], [ALICE])]


def test_a_failed_fetch_does_not_stop_the_reader():
    r, _ = reader()

    def unreachable():
        raise OSError("camera did not answer")

    r.submit_job(unreachable, [ALICE])
    assert r.run_once(lambda img: [CARD])
    assert r.results() == [([], [ALICE])]
    assert not r.run_once(lambda img: [])


def test_each_image_is_shown_to_the_debug_hook_before_ocr():
    shown = []
    r, _ = reader(on_image=shown.append)
    r.submit("frame", [ALICE])
    r.run_once(lambda f: [])
    assert shown == ["frame"]


class Timer:
    """Each call returns the next of the given times (seconds)."""

    def __init__(self, *times):
        self.times = iter(times)

    def __call__(self):
        return next(self.times)


def test_timing_logs_how_long_the_image_and_ocr_took():
    logs = []
    r = CredentialReader(engine_factory=lambda: None, log=logs.append, timing=True,
                         timer=Timer(10.0, 11.25, 11.25, 12.0))
    r.submit("frame", [ALICE])
    r.run_once(lambda f: [CARD])
    assert logs == ["[credential] image ready in 1250 ms, OCR took 750 ms"]


def test_no_timing_lines_unless_asked():
    logs = []
    r = CredentialReader(engine_factory=lambda: None, log=logs.append)
    r.submit("frame", [ALICE])
    r.run_once(lambda f: [CARD])
    assert logs == []


def test_taking_photo_until_the_still_arrives():
    r, _ = reader()
    assert not r.taking_photo()
    r.submit_job(lambda: (r.taking_photo(), lambda b: b), [ALICE], photo=True)
    assert r.taking_photo()
    seen = []
    r.run_once(lambda image: seen.append(image) or [])
    assert seen == [True]          # still "taking" while the job fetched it
    assert not r.taking_photo()    # done once the image is in


def test_a_failed_still_ends_the_photo():
    r, _ = reader()

    def fail():
        raise OSError("camera busy")

    r.submit_job(fail, [ALICE], photo=True)
    r.run_once(lambda image: [])
    assert not r.taking_photo()


def test_stream_frames_are_not_photos():
    r, _ = reader()
    r.submit("frame", [ALICE])
    assert not r.taking_photo()
