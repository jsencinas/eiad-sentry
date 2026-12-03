from sentry.cli import build_parser, status_payload
from sentry.smoothing import PersonResult, Verdict


def result(track_id, verdict, missing=()):
    return PersonResult(track_id, verdict, tuple(missing), {})


def test_waiting_people_are_reported_without_a_ppe_verdict():
    results = {1: result(1, Verdict.MISSING, ["cell phone"]), 2: result(2, Verdict.OK)}
    people = status_payload(results, "", waiting=[1])["people"]
    assert people == [  # no matrículas: the page is for students
        {"id": 1, "verdict": "SIN_CREDENCIAL", "missing": []},
        {"id": 2, "verdict": "OK", "missing": []},
    ]


def test_credential_check_is_off_by_default():
    assert build_parser().parse_args(["--source", "0"]).credential is False
    assert build_parser().parse_args(["--source", "0", "--credential"]).credential is True


def test_the_status_says_when_a_credential_card_is_in_view():
    assert status_payload({}, "")["card_seen"] is False
    assert status_payload({}, "", card_seen=True)["card_seen"] is True


def test_the_card_message_tells_the_person_what_to_do():
    from sentry.output import CARD_READ_TEXT, CARD_TEXT, CARD_TOO_CLOSE_TEXT, card_text

    assert card_text(too_close=False, read=False) == CARD_TEXT
    assert card_text(too_close=True, read=False) == CARD_TOO_CLOSE_TEXT
    assert card_text(too_close=True, read=True) == CARD_READ_TEXT
    from sentry.output import CARD_TOO_FAR_TEXT

    assert card_text(too_close=False, read=False, too_far=True) == CARD_TOO_FAR_TEXT


def test_an_unregistered_matricula_is_shown():
    from sentry.output import card_text

    assert status_payload({}, "", unregistered="A07654321")["unregistered"] == "A07654321"
    assert status_payload({}, "")["unregistered"] is None
    assert card_text(too_close=False, read=True, unregistered="A07654321") == "Matricula A07654321 no registrada"


def test_hold_still_while_the_photo_is_taken():
    from sentry.output import CARD_PHOTO_TEXT, CARD_READ_TEXT, card_text

    assert card_text(too_close=False, read=False, photo=True) == CARD_PHOTO_TEXT
    assert card_text(too_close=False, read=False, too_far=True, photo=True) == CARD_PHOTO_TEXT
    assert card_text(too_close=False, read=True, photo=True) == CARD_READ_TEXT


def test_status_says_when_a_photo_is_being_taken():
    assert status_payload({}, "")["taking_photo"] is False
    assert status_payload({}, "", taking_photo=True)["taking_photo"] is True


# --- may they go in? ----------------------------------------------------------


def test_nobody_identified_yet_means_no_entrance_answer():
    assert status_payload({}, "")["entrance"] is None
    assert status_payload({1: result(1, Verdict.OK)}, "", waiting=[1])["entrance"] is None


def test_an_identified_student_with_the_coat_may_go_in():
    assert status_payload({1: result(1, Verdict.OK)}, "")["entrance"] == "PASS"


def test_an_identified_student_without_the_coat_must_put_it_on():
    assert status_payload({1: result(1, Verdict.MISSING, ["coat"])}, "")["entrance"] == "MISSING"


def test_while_the_coat_is_being_checked_the_answer_waits():
    assert status_payload({1: result(1, Verdict.PENDING)}, "")["entrance"] == "CHECKING"
    assert status_payload({1: result(1, Verdict.UNVERIFIABLE)}, "")["entrance"] == "CHECKING"


def test_with_several_students_one_without_the_coat_stops_the_pass():
    results = {1: result(1, Verdict.OK), 2: result(2, Verdict.MISSING, ["coat"]), 3: result(3, Verdict.PENDING)}
    assert status_payload(results, "")["entrance"] == "MISSING"
    results = {1: result(1, Verdict.OK), 2: result(2, Verdict.PENDING)}
    assert status_payload(results, "")["entrance"] == "CHECKING"


def test_someone_still_waiting_does_not_hide_an_identified_students_answer():
    results = {1: result(1, Verdict.OK), 2: result(2, Verdict.MISSING, ["coat"])}
    assert status_payload(results, "", waiting=[2])["entrance"] == "PASS"
