from sentry.cli import build_parser, status_payload
from sentry.smoothing import PersonResult, Verdict


def result(track_id, verdict, missing=()):
    return PersonResult(track_id, verdict, tuple(missing), {})


def test_waiting_people_are_reported_without_a_ppe_verdict():
    results = {1: result(1, Verdict.MISSING, ["cell phone"]), 2: result(2, Verdict.OK)}
    people = status_payload(results, "", waiting=[1], names={2: "A01234567"})["people"]
    assert people == [
        {"id": 1, "verdict": "SIN_CREDENCIAL", "missing": [], "matricula": None},
        {"id": 2, "verdict": "OK", "missing": [], "matricula": "A01234567"},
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
