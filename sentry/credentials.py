"""Identify students by the matrícula printed on their Tec credential.

Pure logic, no OCR engine, OpenCV or database, so it is tested on its own:

- `find_matriculas`: pick student IDs (A0 + 7 digits, or L0 + 7 digits) out
  of OCR text, fixing the usual OCR confusions (O/0, I/1, S/5, B/8...).
- `find_name`: the student's name, the line just above the matrícula.
- `assign_reads`: give each read to the person holding the card (the text's
  center inside their box), or to the only person in view.
- `IdentityTracker`: one state per tracked person. A matrícula is accepted
  after `confirm_reads` matching reads within `window` seconds, if no other
  matrícula was read as often. Without a registered list, one read is never enough, however confident
  the OCR is: on the camera a wrong matrícula scored 0.93 and correct ones
  0.91-0.98. Only about 1 still in 6 reads the matrícula exactly, so the
  window is long (a minute of holding the card up), and a misread that
  repeats (6 read as 8) must still lose to the right reading. With the
  registered students (`roster`: matrícula -> name), each read goes through
  `check_read`: one read is enough when the name on the card matches the
  registered one, a read whose name belongs to someone else is dropped, and
  unregistered reads do not count against a registered one. Classmates'
  matrículas are often consecutive, so a 6 read as 5 can be another
  registered student: the name is what tells them apart. It also reports who left the frame, and gives a student their
  identity back when the tracker loses them for a moment and starts a new
  track where they were (`rejoin`).
"""

from __future__ import annotations

import re
import time
import unicodedata
from collections import Counter
from difflib import SequenceMatcher
from dataclasses import dataclass, field
from typing import Callable, Iterable, Mapping, Sequence

from sentry.association import Box, Person

# A0/L0 + 7 digits. After the letter, OCR often swaps look-alike characters.
_CANDIDATE = re.compile(r"[AL][0-9OQDIL|!SBZG]{8}")
_TO_DIGIT = str.maketrans({"O": "0", "Q": "0", "D": "0", "I": "1", "L": "1", "|": "1", "!": "1",
                           "S": "5", "B": "8", "Z": "2", "G": "6"})


def find_matriculas(text: str) -> list[str]:
    """Student IDs found in one piece of OCR text, normalized (e.g. "AO1234S67" -> "A01234567")."""
    compact = re.sub(r"[\s\-.:_]", "", text.upper())
    found = []
    for m in _CANDIDATE.finditer(compact):
        candidate = m.group()[0] + m.group()[1:].translate(_TO_DIGIT)
        if candidate[1] == "0" and candidate[2:].isdigit():
            found.append(candidate)
    return found


# Card lines that are not the student's name: the university, campus, term.
_NOT_NAME = re.compile(
    r"\b(tecnol\w*|monterrey|campus|cam|cara|guadal\w*|ene|ago|dic|vigencia|estudiante|alumno)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class TextRead:
    """One piece of text from the OCR, with its box in frame coordinates."""

    text: str
    box: Box
    score: float = 1.0  # the OCR's confidence, 0-1
    local: Box | None = None  # the box in the image the OCR read (the flat card): lines are level there


def find_name(reads: Sequence[TextRead]) -> str | None:
    """The student's name: the line right above the matrícula, letters only, two words or more.

    On a Tec credential the name, matrícula and campus are printed in that
    order, so text elsewhere (the university's name, the term, anything
    behind the card) is never taken for the name. The OCR may split a line
    in pieces; pieces at the same height are joined.

    Positions are taken on the flat card (`local`) when there is one: in the
    stream a tilted card's lines overlap and "above" is not reliable.
    """

    def at(read: TextRead) -> Box:
        return read.local if read.local is not None else read.box

    matricula = next((r for r in reads if find_matriculas(r.text)), None)
    if matricula is None:
        return None
    m = at(matricula)
    h = m.height or 1.0
    above = [r for r in reads if r is not matricula
             and at(r).center[1] < m.center[1] - 0.5 * h and m.y1 - at(r).y2 < 2 * h]
    if not above:
        return None
    nearest = max(above, key=lambda r: at(r).center[1])
    line = sorted((r for r in above if abs(at(r).center[1] - at(nearest).center[1]) < 0.5 * h),
                  key=lambda r: at(r).x1)
    words = " ".join(r.text for r in line).split()
    text = " ".join(words)
    if len(words) >= 2 and all(w.isalpha() for w in words) and not _NOT_NAME.search(text):
        return text
    return None


def assign_reads(reads: Iterable[TextRead], persons: Sequence[Person]) -> dict[int, list[tuple[str, float]]]:
    """(matrícula, OCR score) per track ID: the card's center must be inside the person's box.

    With a single person in view, any matrícula read is theirs (the card is
    often held in front of the body, partly outside the box).
    """
    out: dict[int, list[tuple[str, float]]] = {}
    for read in reads:
        ids = find_matriculas(read.text)
        if not ids:
            continue
        cx, cy = read.box.center
        holders = [p for p in persons if p.box.contains(cx, cy)]
        if len(holders) != 1 and len(persons) == 1:
            holders = list(persons)
        if len(holders) == 1:
            out.setdefault(holders[0].track_id, []).extend((m, read.score) for m in ids)
    return out


_TYPED = re.compile(r"[AL]0[0-9]{7}")


def typed_matricula(text: str) -> str | None:
    """A matrícula typed by hand, normalized ("a0 1234-567" -> "A01234567"), or None if it is not one.

    Unlike OCR text, nothing is guessed: letters are not taken for digits.
    """
    compact = re.sub(r"[\s\-.]", "", text.upper())
    return compact if _TYPED.fullmatch(compact) else None


def _words(name: str) -> list[str]:
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return [w for w in re.split(r"[^a-z]+", plain) if len(w) >= 3]


# Words people type (or database tools show) to mean "no name", compared without
# surrounding brackets: "NULL", "(NULL)" and "[null]" are all no name.
NO_NAME = ("null", "none", "ninguno", "n/a", "na", "-", "")
_BRACKETS = " ()[]<>{}"


def real_name(name: str | None) -> str | None:
    """A student's registered name, or None if it is empty or a placeholder such as "(NULL)"."""
    if name is None or name.strip(_BRACKETS).lower() in NO_NAME:
        return None
    return name.strip()


def names_match(read: str, registered: str, similar: float = 0.75) -> bool:
    """Does a name read by OCR (letters may be wrong, words missing) match a registered one?

    Most of the words read, and at least two, must each look like a word of
    the registered name.
    """
    words, known = _words(read), _words(registered)
    hits = sum(any(SequenceMatcher(None, w, k).ratio() >= similar for k in known) for w in words)
    return hits >= 2 and hits >= 0.6 * len(words)


def _one_digit_off(a: str, b: str) -> bool:
    return len(a) == len(b) and a[:2] == b[:2] and sum(x != y for x, y in zip(a, b)) <= 1


def check_read(matricula: str, name: str | None, roster: Mapping[str, str | None]) -> tuple[str | None, bool]:
    """Check a read against the registered students: (matrícula to count, or None to drop it; trusted).

    Trusted means the name on the card matches the registered student's, so
    one read is enough. When the name matches a registered student whose
    matrícula is one digit off, the digit was misread: count theirs.
    """
    if name:
        owners = [m for m, known in roster.items()
                  if known and _one_digit_off(m, matricula) and names_match(name, known)]
        if len(owners) == 1:
            return owners[0], True
    if matricula not in roster:
        return matricula, False  # refused once confirmed, and shown as not registered
    known = roster[matricula]
    if known and name:
        return None, False  # the name on the card is someone else's
    return matricula, False  # nothing to compare: needs another read


@dataclass
class _Candidate:
    reads: list[tuple[str, float]] = field(default_factory=list)
    trusted: dict[str, float] = field(default_factory=dict)  # matrícula -> when its name matched


@dataclass
class IdentityTracker:
    """Who is who: unidentified people wait for a confirmed matrícula."""

    confirm_reads: int = 2
    window: float = 60.0
    grace: float = 10.0  # seconds a lost student can come back as a new track
    reach: float = 1.0  # how far (in their box widths) from where they were last seen
    clock: Callable[[], float] = time.monotonic
    # The registered students (matrícula -> name or None); with it, reads go through check_read.
    roster: Callable[[], Mapping[str, str | None]] | None = None
    identities: dict[int, str] = field(default_factory=dict)
    _pending: dict[int, _Candidate] = field(default_factory=dict, repr=False)
    _last_seen: dict[int, tuple[Box, float]] = field(default_factory=dict, repr=False)
    _names: dict[int, str] = field(default_factory=dict, repr=False)
    # Every track that has held a matrícula, to tell a flickering tracker from a real return.
    _holders: dict[int, str] = field(default_factory=dict, repr=False)
    _returned: set[int] = field(default_factory=set, repr=False)
    _rejected: tuple[str, float] | None = field(default=None, repr=False)

    def note_name(self, track_id: int, name: str) -> None:
        """A name read from the card this track holds (kept until they are identified or leave).

        OCR sometimes cuts a name short, so the longest one read is kept: it is
        the one saved for a student registered without a name.
        """
        if len(name) > len(self._names.get(track_id, "")):
            self._names[track_id] = name

    def name_of(self, track_id: int) -> str | None:
        return self._names.get(track_id)

    def reject(self, track_id: int) -> None:
        """Undo an identification (the matrícula is not registered): they must show a valid credential."""
        matricula = self.identities.pop(track_id, None)
        self._pending.pop(track_id, None)
        self._last_seen.pop(track_id, None)
        if matricula is not None:
            self._rejected = (matricula, self.clock())

    def recently_rejected(self, within: float = 10.0) -> str | None:
        """The last matrícula rejected in the last `within` seconds, to tell the person."""
        if self._rejected is None or self.clock() - self._rejected[1] > within:
            return None
        return self._rejected[0]

    def rejoin(self, persons: Sequence[Person]) -> dict[int, int]:
        """Hand identities over to new tracks of the same students; return new -> old track ID.

        A student is the same if an identified track stopped being seen less
        than `grace` seconds ago, and a new, unidentified one appeared near
        where it was last seen. The nearest lost track wins.
        """
        now = self.clock()
        visible = {p.track_id for p in persons}
        for p in persons:
            if p.track_id in self.identities:
                self._last_seen[p.track_id] = (p.box, now)
        lost = {
            t: box for t, (box, seen) in self._last_seen.items()
            if t not in visible and t in self.identities and now - seen <= self.grace
        }
        moved = {}
        self._returned = set()
        for p in persons:
            if p.track_id in self.identities or not lost:
                continue
            px, py = p.box.center

            def distance(t: int) -> float:
                lx, ly = lost[t].center
                return ((px - lx) ** 2 + (py - ly) ** 2) ** 0.5

            old = min(lost, key=distance)
            if distance(old) > self.reach * lost[old].width:
                continue
            matricula = self.identities.pop(old)
            if self._holders.get(p.track_id) == matricula:
                self._returned.add(p.track_id)
            self.identities[p.track_id] = self._holders[p.track_id] = self._holders[old] = matricula
            self._last_seen[p.track_id] = (p.box, now)
            del self._last_seen[old], lost[old]
            self._pending.pop(p.track_id, None)
            moved[p.track_id] = old
        return moved

    def returned(self, track_id: int) -> bool:
        """True if the last rejoin gave `track_id` back an identity it already held (tracker flicker)."""
        return track_id in self._returned

    def identify(self, track_id: int, matricula: str) -> None:
        """Identify a track directly (the matrícula was typed by hand, not read from the card)."""
        self.identities[track_id] = matricula
        self._pending.pop(track_id, None)

    def needs_credential(self, track_ids: Iterable[int]) -> list[int]:
        return [t for t in track_ids if t not in self.identities]

    def add_reads(self, reads: Mapping[int, Sequence[tuple[str, float]]]) -> dict[int, str]:
        """Feed (matrícula, OCR score) reads per track; return the identities confirmed just now."""
        now = self.clock()
        confirmed = {}
        for track_id, ids in reads.items():
            if track_id in self.identities:
                continue
            cand = self._pending.setdefault(track_id, _Candidate())
            cand.reads = [(m, t) for m, t in cand.reads if now - t <= self.window]
            cand.trusted = {m: t for m, t in cand.trusted.items() if now - t <= self.window}
            roster = self.roster() if self.roster is not None else None
            for m, _ in ids:
                if roster is None:
                    cand.reads.append((m, now))
                    continue
                m, trusted = check_read(m, self._names.get(track_id), roster)
                if m is None:
                    continue
                cand.reads.append((m, now))
                if trusted:
                    cand.trusted[m] = now
            counts = Counter(m for m, _ in cand.reads)
            trusted = [(m, c) for m, c in counts.most_common() if m in cand.trusted]
            known = [(m, c) for m, c in counts.most_common() if roster is not None and m in roster]
            if trusted:  # the name matched: one read is enough, unless another one matched as often
                ranked, needed = trusted[:2], 1
            elif known:  # unregistered misreads do not count against a registered matrícula
                ranked, needed = known[:2], self.confirm_reads
            else:
                ranked, needed = counts.most_common(2), self.confirm_reads
            if not ranked:
                continue
            matricula, count = ranked[0]
            runner_up = ranked[1][1] if len(ranked) > 1 else 0
            if count >= needed and count > runner_up:
                self.identities[track_id] = matricula
                self._pending.pop(track_id, None)
                confirmed[track_id] = matricula
        return confirmed

    def forget_missing(self, tracked_ids: Iterable[int]) -> dict[int, str]:
        """Drop people no longer tracked; return the identified ones who left."""
        still = set(tracked_ids)
        left = {t: m for t, m in self.identities.items() if t not in still}
        for t in left:
            del self.identities[t]
            self._last_seen.pop(t, None)
        for t in [t for t in self._names if t not in still]:
            del self._names[t]
        for t in [t for t in self._holders if t not in still]:
            del self._holders[t]
        for t in [t for t in self._pending if t not in still]:
            del self._pending[t]
        return left
