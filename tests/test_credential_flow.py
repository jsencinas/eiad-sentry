"""How the detector loop asks for OCR: stream frames, or a still of a held-up card."""

from types import SimpleNamespace

from sentry.association import Box, Person
from sentry.cli import update_identities
from sentry.credentials import IdentityTracker

ALICE = Person(1, Box(0, 0, 300, 600))
CARD = Box(100, 100, 260, 200)


class FakeReader:
    def __init__(self):
        self.frames, self.jobs = [], []

    def results(self):
        return []

    def due(self):
        return True

    def submit(self, frame, persons):
        self.frames.append(frame)

    def submit_job(self, job, persons):
        self.jobs.append(job)


class FakeFrame:
    shape = (640, 480, 3)

    def copy(self):
        return self


class Trigger:
    def __init__(self, fire):
        self.fire = fire

    def update(self, cards):
        return cards[0] if self.fire and cards else None


def step(reader, trigger=None, still=None, cards=()):
    return update_identities(
        IdentityTracker(), reader, SimpleNamespace(tracked_ids=[1]), {1: None},
        SimpleNamespace(persons=[ALICE]), FakeFrame(), None,
        cards=list(cards), trigger=trigger, still=still,
    )


def test_without_stills_the_stream_frame_is_read():
    reader = FakeReader()
    assert step(reader) == [1]
    assert len(reader.frames) == 1 and reader.jobs == []


def test_a_still_is_taken_when_a_card_is_held_up():
    reader = FakeReader()
    asked = []
    step(reader, Trigger(fire=True), still=lambda card, frame: asked.append(card) or "job", cards=[CARD])
    assert asked == [CARD]
    assert reader.jobs == ["job"] and reader.frames == []


def test_no_still_and_no_frame_until_the_card_is_held_still():
    reader = FakeReader()
    step(reader, Trigger(fire=False), still=lambda card, frame: "job", cards=[CARD])
    assert reader.jobs == [] and reader.frames == []


def test_no_still_while_the_card_is_too_close_to_focus():
    reader = FakeReader()
    step(reader, Trigger(fire=True), still=lambda card, frame: "job", cards=[Box(20, 100, 460, 300)])
    assert reader.jobs == []
