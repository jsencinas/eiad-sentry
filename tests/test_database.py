import pytest

from sentry.database import (
    NO_SIGNAL,
    DatabaseWriter,
    LiveState,
    incident_params,
    live_state,
    parse_db_map,
)
from sentry.smoothing import PersonResult, Verdict

BOTH = {"glasses": ("glasses",), "coat": ("coat",)}


def person(track_id, verdict, missing=()):
    return PersonResult(track_id, verdict, tuple(missing), {})


# --- item mapping ---------------------------------------------------------


def test_real_items_map_to_themselves():
    assert parse_db_map(None, ["glasses", "coat"]) == BOTH


def test_demo_item_is_mapped_explicitly():
    assert parse_db_map("cell phone=glasses", ["cell phone"]) == {"cell phone": ("glasses",)}


def test_one_demo_item_can_stand_for_glasses_and_coat():
    assert parse_db_map("cell phone=glasses+coat", ["cell phone"]) == {"cell phone": ("glasses", "coat")}


def test_unmapped_demo_item_fails_with_an_example():
    with pytest.raises(ValueError, match='--db-map "backpack=glasses"'):
        parse_db_map(None, ["backpack"])


@pytest.mark.parametrize(
    "text, message",
    [
        ("cell phone=boots", "not one of"),
        ("cell phone=glasses+boots", "not one of"),
        ("cup=glasses", "not a required item"),
        ("cell phone", "should look like"),
    ],
)
def test_bad_mappings_are_rejected(text, message):
    with pytest.raises(ValueError, match=message):
        parse_db_map(text, ["cell phone"])


# --- live state -----------------------------------------------------------


def test_nobody_in_view():
    assert live_state({}, BOTH) == LiveState(0, 0, 0, False, "CONFIRMADA")


def test_counts_who_lacks_each_item():
    results = {
        1: person(1, Verdict.OK),
        2: person(2, Verdict.MISSING, ["glasses"]),
        3: person(3, Verdict.MISSING, ["glasses", "coat"]),
    }
    assert live_state(results, BOTH) == LiveState(3, 2, 1, False, "CONFIRMADA")


def test_everyone_ok_is_protected():
    results = {1: person(1, Verdict.OK), 2: person(2, Verdict.OK)}
    assert live_state(results, BOTH) == LiveState(2, 0, 0, True, "CONFIRMADA")


def test_undecided_people_make_it_pending():
    results = {1: person(1, Verdict.OK), 2: person(2, Verdict.PENDING)}
    assert live_state(results, BOTH).status == "PENDIENTE"
    assert not live_state(results, BOTH).protected


def test_a_confirmed_absence_is_not_pending():
    results = {1: person(1, Verdict.PENDING), 2: person(2, Verdict.MISSING, ["coat"])}
    assert live_state(results, BOTH).status == "CONFIRMADA"


# --- incidents ------------------------------------------------------------


def test_incident_says_what_is_missing():
    assert incident_params(7, ["coat"], BOTH, "/out/a.jpg") == (7, False, True, "/out/a.jpg")
    assert incident_params(8, ["glasses", "coat"], BOTH, None) == (8, True, True, None)


def test_demo_item_is_recorded_as_its_database_item():
    assert incident_params(3, ["cell phone"], {"cell phone": ("glasses",)}, None) == (3, True, False, None)


def test_without_the_demo_item_both_are_missing():
    phone_is_both = {"cell phone": ("glasses", "coat")}
    assert incident_params(3, ["cell phone"], phone_is_both, None) == (3, True, True, None)
    results = {1: person(1, Verdict.MISSING, ["cell phone"]), 2: person(2, Verdict.OK)}
    assert live_state(results, phone_is_both) == LiveState(2, 1, 1, False, "CONFIRMADA")


# --- writer ---------------------------------------------------------------


class FakeCursor:
    def __init__(self, db):
        self.db = db
        self.rowcount = 1

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params):
        if self.db.fail:
            raise OSError("connection refused")
        if sql.lstrip().startswith("SELECT"):  # the list of registered students
            self.db.roster_reads += 1
            self.rows = [(m, None) for m in sorted(self.db.registered)]
            return
        found = [(sql.find(f"public.{t}"), t) for t in ("incidencias", "personas", "accesos", "estado_laboratorio")]
        table = min((i, t) for i, t in found if i >= 0)[1]  # the table written to comes first
        self.db.writes.append((table, params))
        self.db.next_id += 1
        self.rows = [(self.db.next_id,)]
        if table == "accesos" and "INSERT" in sql and params[0] not in self.db.registered:
            self.rows = []  # INSERT ... SELECT from personas: nothing for an unknown matrícula

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


class FakeDB:
    def __init__(self):
        self.writes = []
        self.registered = {"A01234567"}
        self.roster_reads = 0
        self.next_id = 100
        self.fail = False
        self.connections = 0

    def connect(self, dsn):
        if self.fail:
            raise OSError("connection refused")
        self.connections += 1
        return self

    def cursor(self):
        return FakeCursor(self)

    def close(self):
        pass

    def live_writes(self):
        return [p for t, p in self.writes if t == "estado_laboratorio"]


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def make_writer(item_map=BOTH, credentials=False):
    db, clock, logs = FakeDB(), Clock(), []
    writer = DatabaseWriter("dsn", item_map, credentials=credentials, refresh=2.0, stale_after=5.0,
                            connect=db.connect, clock=clock, log=logs.append)
    return writer, db, clock, logs


def test_live_state_is_written_on_change_and_as_a_heartbeat():
    writer, db, clock, _ = make_writer()
    writer.live({1: person(1, Verdict.OK)})
    writer.step()
    writer.step()  # nothing changed, heartbeat not due yet
    assert len(db.live_writes()) == 1

    writer.live({1: person(1, Verdict.MISSING, ["coat"])})
    writer.step()  # changed: written at once
    clock.t = 1.9
    writer.live({1: person(1, Verdict.MISSING, ["coat"])})
    writer.step()
    clock.t = 2.5
    writer.live({1: person(1, Verdict.MISSING, ["coat"])})
    writer.step()  # heartbeat
    assert len(db.live_writes()) == 3
    assert db.live_writes()[-1] == LiveState(1, 0, 1, False, "CONFIRMADA").params()


def test_no_frames_means_no_signal():
    writer, db, clock, _ = make_writer()
    writer.live({1: person(1, Verdict.OK)})
    writer.step()
    clock.t = 6.0  # stream stalled: no live() for longer than stale_after
    writer.step()
    assert db.live_writes()[-1] == NO_SIGNAL.params()


def test_incidents_are_inserted_with_what_is_missing():
    writer, db, _, _ = make_writer({"cell phone": ("glasses",)})
    writer.incident(4, ["cell phone"], "/out/x.jpg")
    writer.step()
    assert ("incidencias", (4, True, False, "/out/x.jpg", None)) in db.writes


def test_database_outage_keeps_incidents_and_retries():
    writer, db, _, logs = make_writer()
    db.fail = True
    writer.incident(1, ["glasses"])
    writer.live({1: person(1, Verdict.MISSING, ["glasses"])})
    writer.step()
    writer.step()
    assert db.writes == []
    assert logs == ["[db] write failed, will retry: connection refused"]  # logged once

    db.fail = False
    writer.step()
    assert ("incidencias", (1, True, False, None, None)) in db.writes
    assert db.live_writes() == [LiveState(1, 1, 0, False, "CONFIRMADA").params()]
    assert logs[-1] == "[db] Writing again"


def test_close_flushes_and_marks_no_signal():
    writer, db, _, _ = make_writer()
    writer.live({1: person(1, Verdict.OK)})
    writer.incident(2, ["coat"])
    writer.close()
    assert ("incidencias", (2, False, True, None, None)) in db.writes
    assert db.live_writes()[-1] == NO_SIGNAL.params()


# --- credential check ---------------------------------------------------------


def test_unidentified_people_are_counted_but_not_judged():
    results = {1: person(1, Verdict.MISSING, ["glasses"]), 2: person(2, Verdict.MISSING, ["coat"])}
    state = live_state(results, BOTH, unidentified={2})
    assert state == LiveState(2, 1, 0, False, "CONFIRMADA", without_credential=1)


def test_waiting_for_a_credential_is_pending_not_protected():
    state = live_state({1: person(1, Verdict.OK)}, BOTH, unidentified={1})
    assert (state.status, state.protected, state.without_credential) == ("PENDIENTE", False, 1)


def test_identified_student_gets_an_entry_and_their_incidents():
    writer, db, _, _ = make_writer(credentials=True)
    writer.identified(5, "A01234567")
    writer.incident(5, ["coat"], "/out/a.jpg")
    writer.incident(9, ["coat"])  # someone else, not identified
    writer.step()
    assert db.writes[0] == ("accesos", ("A01234567",))
    assert ("incidencias", (5, False, True, "/out/a.jpg", "A01234567")) in db.writes
    assert ("incidencias", (9, False, True, None, None)) in db.writes


def test_the_registered_list_is_read_and_refreshed():
    writer, db, clock, _ = make_writer(credentials=True)
    assert not writer.is_registered("A01234567")  # not read yet
    writer.step()
    assert writer.is_registered("A01234567") and not writer.is_registered("A07654321")
    db.registered.add("A07654321")  # registered on the dashboard
    clock.t = 5.0
    writer.step()
    assert not writer.is_registered("A07654321")
    clock.t = 10.0
    writer.step()
    assert writer.is_registered("A07654321") and db.roster_reads == 2


def test_an_empty_name_is_filled_in_from_the_credential():
    writer, db, _, logs = make_writer(credentials=True)
    writer.identified(5, "A01234567", "Ana López Ruiz")
    writer.step()
    assert db.writes[0] == ("personas", ("Ana López Ruiz", "A01234567"))
    assert db.writes[1] == ("accesos", ("A01234567",))
    assert any("Ana López Ruiz" in line for line in logs)


def test_a_student_removed_from_the_list_gets_no_entry():
    writer, db, _, logs = make_writer(credentials=True)
    writer.identified(5, "A07654321")  # not registered (any more)
    writer.incident(5, ["coat"])
    writer.step()
    assert ("incidencias", (5, False, True, None, None)) in db.writes
    assert any("not registered" in line for line in logs)


def test_an_unregistered_credential_is_shown_on_the_dashboard():
    writer, db, _, _ = make_writer(credentials=True)
    writer.unregistered("A07654321")
    writer.step()
    assert ("estado_laboratorio", ("A07654321",)) in db.writes


def test_leaving_the_frame_closes_the_entry():
    writer, db, _, _ = make_writer(credentials=True)
    writer.identified(5, "A01234567")
    writer.step()
    acceso_id = 101
    writer.departed(5)
    writer.departed(5)  # a second report does nothing
    writer.step()
    assert [w for w in db.writes if w[0] == "accesos"] == [("accesos", ("A01234567",)), ("accesos", (acceso_id,))]


def test_a_rejoined_student_keeps_their_entry():
    writer, db, _, _ = make_writer(credentials=True)
    writer.identified(5, "A01234567")
    writer.rejoined(8, 5)
    writer.incident(8, ["coat"])
    writer.departed(5)  # the old track: nothing to close any more
    writer.step()
    assert [w for w in db.writes if w[0] == "accesos"] == [("accesos", ("A01234567",))]
    assert ("incidencias", (8, False, True, None, "A01234567")) in db.writes
    writer.departed(8)
    writer.step()
    assert ("accesos", (101,)) in db.writes


def test_stopping_the_detector_closes_open_entries():
    writer, db, _, _ = make_writer(credentials=True)
    writer.identified(5, "A01234567")
    writer.close()
    assert ("accesos", (101,)) in db.writes


def test_live_state_includes_the_waiting_count_only_with_credentials():
    for credentials, size in ((False, 7), (True, 8)):
        writer, db, _, _ = make_writer(credentials=credentials)
        writer.live({1: person(1, Verdict.OK)}, unidentified={1})
        writer.step()
        assert len(db.live_writes()[-1]) == size
