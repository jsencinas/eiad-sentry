import pytest

from sentry.association import Box, Person
from sentry.credentials import IdentityTracker, TextRead, assign_reads, find_matriculas, find_name


@pytest.mark.parametrize(
    "text, expected",
    [
        ("A01234567", ["A01234567"]),
        ("Matricula: A01234567", ["A01234567"]),
        ("a0 1234 567", ["A01234567"]),          # spaces and lower case
        ("AO1234S67", ["A01234567"]),            # O for 0, S for 5
        ("A0I23456B", ["A01234568"]),            # I for 1, B for 8
        ("L01234567", ["L01234567"]),
        ("TECNOLOGICO DE MONTERREY", []),
        ("A1234567", []),                         # too short
        ("B01234567", []),                        # not a student prefix
        ("#300 MISSING: cell phone", []),
    ],
)
def test_matriculas_are_found_and_normalized(text, expected):
    assert find_matriculas(text) == expected


def person(track_id, x1, x2):
    return Person(track_id, Box(x1, 0, x2, 400))


def card_at(x, text="A01234567", score=0.95):
    return TextRead(text, Box(x - 20, 100, x + 20, 120), score)


def test_card_goes_to_the_person_holding_it():
    persons = [person(1, 0, 200), person(2, 250, 450)]
    assert assign_reads([card_at(300)], persons) == {2: [("A01234567", 0.95)]}


def test_card_between_two_people_is_ignored():
    persons = [person(1, 0, 200), person(2, 250, 450)]
    assert assign_reads([card_at(225)], persons) == {}


def test_with_one_person_any_card_is_theirs():
    assert assign_reads([card_at(500)], [person(7, 0, 200)]) == {7: [("A01234567", 0.95)]}


def test_text_without_a_matricula_is_ignored():
    assert assign_reads([card_at(100, "TECNOLOGICO")], [person(1, 0, 200)]) == {}


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


SURE, UNSURE = 0.95, 0.8


def test_one_read_is_never_enough_however_sure():
    ids = IdentityTracker(clock=Clock())
    assert ids.add_reads({1: [("A01234567", 0.99)]}) == {}
    assert ids.needs_credential([1]) == [1]


def test_two_matching_reads_identify_the_person():
    clock = Clock()
    ids = IdentityTracker(clock=clock)
    ids.add_reads({1: [("A01234567", UNSURE)]})
    clock.t = 1.0
    assert ids.add_reads({1: [("A01234567", UNSURE)]}) == {1: "A01234567"}
    assert ids.needs_credential([1, 2]) == [2]


def test_a_misread_does_not_count_towards_another_id():
    clock = Clock()
    ids = IdentityTracker(clock=clock)
    ids.add_reads({1: [("A01234567", UNSURE)]})
    clock.t = 1.0
    assert ids.add_reads({1: [("A01234561", UNSURE)]}) == {}


def test_reads_too_far_apart_do_not_confirm():
    clock = Clock()
    ids = IdentityTracker(clock=clock)
    ids.add_reads({1: [("A01234567", UNSURE)]})
    clock.t = 61.0
    assert ids.add_reads({1: [("A01234567", UNSURE)]}) == {}


def test_reads_about_40_s_apart_confirm():
    # On the camera, the two exact reads of a card held up came 41 s apart.
    clock = Clock()
    ids = IdentityTracker(clock=clock)
    ids.add_reads({1: [("A01234567", UNSURE)]})
    clock.t = 41.0
    assert ids.add_reads({1: [("A01234567", UNSURE)]}) == {1: "A01234567"}


def test_the_right_reading_wins_over_scattered_misreads():
    # The reads of one card held up for a minute, OCR misreads included.
    clock = Clock()
    ids = IdentityTracker(clock=clock)
    reads = ["A01234568", "A01234767", "A01234567", "A01284568", "A01234567"]
    confirmed = {}
    for t, m in enumerate(reads):
        clock.t = 10.0 * t
        confirmed |= ids.add_reads({1: [(m, UNSURE)]})
    assert confirmed == {1: "A01234567"}


def identify(ids, reads):
    """Two matching reads, as the tracker needs."""
    ids.add_reads(reads)
    return ids.add_reads(reads)


def test_people_who_leave_are_reported_once():
    clock = Clock()
    ids = IdentityTracker(clock=clock)
    identify(ids, {1: [("A01234567", SURE)], 2: [("A07654321", SURE)]})
    assert ids.forget_missing([2]) == {1: "A01234567"}
    assert ids.forget_missing([2]) == {}
    assert ids.identities == {2: "A07654321"}


def line(text, x, y, height=20):
    return TextRead(text, Box(x, y, x + 12 * len(text), y + height))


def card(*names_and_more):
    """A Tec card's lines as the OCR places them (made-up students)."""
    university = [line("Tecnologice", 60, 40), line("de Monterrey", 60, 70)]
    return university + list(names_and_more)


def test_the_name_is_the_line_above_the_matricula():
    reads = card(line("Ana Sofía Ramírez Torres", 30, 300), line("A01234567", 30, 325),
                 line("CAMPUS GUADALAIARA", 30, 350), line("Ago-Dic 2026", 30, 380))
    assert find_name(reads) == "Ana Sofía Ramírez Torres"


def test_a_name_split_in_pieces_is_joined():
    reads = card(line("Luis Fernando Ortega", 30, 300), line("Peña", 300, 302), line("A07654321", 30, 325))
    assert find_name(reads) == "Luis Fernando Ortega Peña"


def test_on_a_tilted_card_the_name_is_found_on_the_flat_card():
    # In the stream the tilted lines' boxes overlap; on the flat card they are level.
    name = TextRead("Ana Sofía Ramírez Torres", Box(30, 280, 330, 400), 0.95, local=Box(30, 300, 330, 320))
    matricula = TextRead("A01234567", Box(40, 290, 150, 350), 0.95, local=Box(30, 325, 140, 345))
    assert find_name([name, matricula]) == "Ana Sofía Ramírez Torres"


def test_text_far_above_the_matricula_is_not_the_name():
    # Handwriting on a whiteboard behind the card, not the card's name line.
    reads = [line("MATS EL", 400, 100), line("A01234567", 30, 325)]
    assert find_name(reads) is None


def test_no_name_without_a_matricula():
    assert find_name(card(line("Ana Sofía Ramírez Torres", 30, 300))) is None


def test_the_line_above_must_look_like_a_name():
    assert find_name([line("CAMPUS GUADALAIARA", 30, 300), line("A01234567", 30, 325)]) is None
    assert find_name([line("Ago-Dic 2026", 30, 300), line("A01234567", 30, 325)]) is None


def lost_and_found(clock, gap, new_box):
    """Student #1 is identified, the tracker loses them, and #2 appears `gap` seconds later."""
    ids = IdentityTracker(grace=10.0, clock=clock)
    identify(ids, {1: [("A01234567", SURE)]})
    ids.rejoin([Person(1, Box(100, 0, 300, 600))])
    clock.t = gap
    return ids, ids.rejoin([Person(2, new_box)])


def test_a_lost_student_gets_their_identity_back():
    ids, moved = lost_and_found(Clock(), 3.0, Box(140, 0, 340, 600))
    assert moved == {2: 1}
    assert ids.identities == {2: "A01234567"}
    assert ids.forget_missing([2]) == {}  # #1 is not reported as gone


def test_someone_appearing_far_away_is_not_the_lost_student():
    ids, moved = lost_and_found(Clock(), 3.0, Box(900, 0, 1100, 600))
    assert moved == {} and ids.needs_credential([2]) == [2]


def test_after_the_grace_period_a_new_track_needs_the_credential():
    ids, moved = lost_and_found(Clock(), 15.0, Box(140, 0, 340, 600))
    assert moved == {} and ids.needs_credential([2]) == [2]


def test_an_identified_student_still_in_view_is_not_handed_over():
    clock = Clock()
    ids = IdentityTracker(clock=clock)
    identify(ids, {1: [("A01234567", SURE)]})
    alice, bob = Person(1, Box(100, 0, 300, 600)), Person(2, Box(150, 0, 350, 600))
    assert ids.rejoin([alice, bob]) == {}
    assert ids.needs_credential([1, 2]) == [2]


def test_a_rejected_student_must_show_a_valid_credential_again():
    clock = Clock()
    ids = IdentityTracker(clock=clock)
    identify(ids, {1: [("A07654321", SURE)]})
    ids.reject(1)
    assert ids.needs_credential([1]) == [1]
    assert ids.recently_rejected() == "A07654321"
    assert ids.add_reads({1: [("A07654321", SURE)]}) == {}  # two new reads are needed
    clock.t = 11.0
    assert ids.recently_rejected() is None


def test_a_name_read_once_is_remembered_until_they_leave():
    ids = IdentityTracker(clock=Clock())
    ids.note_name(1, "Ana Sofía Ramírez Torres")
    assert ids.name_of(1) == "Ana Sofía Ramírez Torres"
    ids.forget_missing([])
    assert ids.name_of(1) is None


REGISTERED = {"A01234567", "A07777777"}


def test_one_read_of_a_registered_matricula_identifies():
    ids = IdentityTracker(clock=Clock(), registered=REGISTERED.__contains__)
    assert ids.add_reads({1: [("A01234567", UNSURE)]}) == {1: "A01234567"}


def test_an_unregistered_matricula_still_needs_two_reads():
    clock = Clock()
    ids = IdentityTracker(clock=clock, registered=REGISTERED.__contains__)
    assert ids.add_reads({1: [("A09999999", SURE)]}) == {}
    clock.t = 1.0
    assert ids.add_reads({1: [("A09999999", SURE)]}) == {1: "A09999999"}  # then refused as unregistered


def test_an_unregistered_misread_does_not_hold_back_a_registered_read():
    # On the camera a 6 was once read as 5: that matrícula is not registered.
    clock = Clock()
    ids = IdentityTracker(clock=clock, registered=REGISTERED.__contains__)
    assert ids.add_reads({1: [("A01234561", SURE)]}) == {}
    clock.t = 1.0
    assert ids.add_reads({1: [("A01234567", UNSURE)]}) == {1: "A01234567"}


def test_two_registered_matriculas_read_once_each_wait_for_another_read():
    clock = Clock()
    ids = IdentityTracker(clock=clock, registered=REGISTERED.__contains__)
    assert ids.add_reads({1: [("A01234567", UNSURE), ("A07777777", UNSURE)]}) == {}
    clock.t = 1.0
    assert ids.add_reads({1: [("A07777777", UNSURE)]}) == {1: "A07777777"}
