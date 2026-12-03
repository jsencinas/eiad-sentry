"""Alerts are rate-limited per person, even when the tracker renumbers them."""

from sentry.cooldown import Cooldown
from sentry.output import AlertDispatcher
from sentry.smoothing import PersonResult, Verdict


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def missing(track_id):
    return {track_id: PersonResult(track_id, Verdict.MISSING, ("coat",), {})}


def dispatcher(key=None):
    fired = []
    clock = FakeClock()
    kwargs = {} if key is None else {"key": key}
    alerts = AlertDispatcher(Cooldown(60, clock), hook=lambda t, m, f, d: fired.append(t), **kwargs)
    return alerts, clock, fired


def test_without_identities_each_track_has_its_own_cooldown():
    alerts, _, fired = dispatcher()
    alerts(missing(1), None)
    alerts(missing(1), None)
    alerts(missing(2), None)
    assert fired == [1, 2]


def test_a_renumbered_person_is_not_alerted_again_within_the_cooldown():
    # The tracker gave the same student #271, #284 and #308 within a minute.
    same_student = {271: "A01234565", 284: "A01234565", 308: "A01234565"}
    alerts, clock, fired = dispatcher(key=lambda t: same_student.get(t, t))
    alerts(missing(271), None)
    clock.now = 11
    alerts(missing(284), None)
    clock.now = 47
    alerts(missing(308), None)
    assert fired == [271]
    clock.now = 60
    alerts(missing(308), None)
    assert fired == [271, 308]
