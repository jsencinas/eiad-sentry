"""How the detector loop asks for OCR: stream frames, or a still of a held-up card."""

from types import SimpleNamespace

from sentry.association import Box, Person
from sentry.cli import identify_typed, update_identities
from sentry.credentials import IdentityTracker, TextRead

ALICE = Person(1, Box(0, 0, 300, 600))
CARD = Box(100, 100, 260, 200)


class FakeReader:
    def __init__(self):
        self.frames, self.jobs, self.photos = [], [], []

    def results(self):
        return []

    def due(self):
        return True

    def submit(self, frame, persons):
        self.frames.append(frame)

    def submit_job(self, job, persons, photo=False):
        self.jobs.append(job)
        self.photos.append(photo)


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
    assert reader.photos == [True]  # the live view says to hold it still until the still is taken


def test_no_still_and_no_frame_until_the_card_is_held_still():
    reader = FakeReader()
    step(reader, Trigger(fire=False), still=lambda card, frame: "job", cards=[CARD])
    assert reader.jobs == [] and reader.frames == []


def test_no_still_while_the_card_is_too_close_to_focus():
    reader = FakeReader()
    step(reader, Trigger(fire=True), still=lambda card, frame: "job", cards=[Box(20, 100, 460, 300)])
    assert reader.jobs == []


def test_no_still_while_the_card_is_too_far_to_read():
    reader = FakeReader()
    step(reader, Trigger(fire=True), still=lambda card, frame: "job", cards=[Box(100, 100, 200, 160)])
    assert reader.jobs == []


class ReadingReader(FakeReader):
    """Returns the same OCR read of a card every time it is asked."""

    def __init__(self, text):
        super().__init__()
        self.text = text

    def results(self):
        return [([TextRead(self.text, CARD, 0.95)], [ALICE])]


class FakeDB:
    def __init__(self, registered):
        # A set of matrículas, or matrícula -> name.
        self.registered = registered if isinstance(registered, dict) else dict.fromkeys(registered)
        self.calls = []

    def roster(self):
        return self.registered

    def is_registered(self, matricula):
        return matricula in self.registered

    def identified(self, track_id, matricula, name=None):
        self.calls.append(("identified", track_id, matricula))

    def unregistered(self, matricula):
        self.calls.append(("unregistered", matricula))

    def departed(self, track_id):
        self.calls.append(("departed", track_id))


def read_twice(identities, reader, db):
    for _ in range(2):
        waiting = update_identities(
            identities, reader, SimpleNamespace(tracked_ids=[1]), {1: None},
            SimpleNamespace(persons=[ALICE]), FakeFrame(), db,
        )
    return waiting


def test_a_registered_student_is_identified():
    identities, db = IdentityTracker(), FakeDB({"A01234567"})
    assert read_twice(identities, ReadingReader("A01234567"), db) == []
    assert db.calls == [("identified", 1, "A01234567")]


def test_an_unregistered_credential_is_refused_and_reported():
    identities, db = IdentityTracker(), FakeDB(set())
    assert read_twice(identities, ReadingReader("A07654321"), db) == [1]
    assert db.calls == [("unregistered", "A07654321")]
    assert identities.recently_rejected() == "A07654321"


class NamedReader(FakeReader):
    """A card read with its name line above the matrícula."""

    def __init__(self, name, matricula):
        super().__init__()
        self.lines = [TextRead(name, Box(100, 60, 260, 90), 0.9), TextRead(matricula, CARD, 0.99)]

    def results(self):
        return [(self.lines, [ALICE])]


def step_once(identities, reader, db):
    return update_identities(
        identities, reader, SimpleNamespace(tracked_ids=[1]), {1: None},
        SimpleNamespace(persons=[ALICE]), FakeFrame(), db,
    )


def test_with_the_database_one_read_with_the_registered_name_is_enough():
    db = FakeDB({"A01234565": "Ana Sofía Ramírez Torres"})
    identities = IdentityTracker(roster=db.roster)
    assert step_once(identities, NamedReader("Ana Sofía Ramírez Torres", "A01234565"), db) == []
    assert db.calls == [("identified", 1, "A01234565")]


def test_a_classmates_card_misread_by_one_digit_is_theirs():
    db = FakeDB({"A01234565": "Ana Sofía Ramírez Torres", "A01234566": "Luis Fernando Ortega Peña"})
    identities = IdentityTracker(roster=db.roster)
    assert step_once(identities, NamedReader("Luis Fernando Ortega Peña", "A01234565"), db) == []
    assert db.calls == [("identified", 1, "A01234566")]


def test_a_typed_registered_matricula_identifies_the_person():
    db = FakeDB({"A01234565": "Ana Sofía Ramírez Torres"})
    identities = IdentityTracker(roster=db.roster)
    ok, message = identify_typed(identities, db, 1, "a0 1234 565", waiting=[1])
    assert ok and "A01234565" in message
    assert identities.identities == {1: "A01234565"}
    assert db.calls == [("identified", 1, "A01234565")]


def test_a_typed_unregistered_matricula_is_refused():
    db = FakeDB({"A01234565": "Ana Sofía Ramírez Torres"})
    identities = IdentityTracker(roster=db.roster)
    ok, message = identify_typed(identities, db, 1, "A07654321", waiting=[1])
    assert not ok and "no registrada" in message
    assert identities.identities == {} and db.calls == []


def test_a_typed_matricula_must_look_like_one():
    identities, db = IdentityTracker(), FakeDB(set())
    ok, _ = identify_typed(identities, db, 1, "12345", waiting=[1])
    assert not ok and identities.identities == {}


def test_a_typed_matricula_only_for_someone_still_waiting():
    db = FakeDB({"A01234565": None})
    identities = IdentityTracker(roster=db.roster)
    ok, _ = identify_typed(identities, db, 7, "A01234565", waiting=[1])
    assert not ok and identities.identities == {} and db.calls == []


def test_without_a_database_any_well_formed_matricula_is_accepted():
    identities = IdentityTracker()
    ok, _ = identify_typed(identities, None, 1, "A01234565", waiting=[1])
    assert ok and identities.identities == {1: "A01234565"}
