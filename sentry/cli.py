"""Command line entry point: stream -> inference -> tracking -> smoothing -> alerts."""

from __future__ import annotations

import argparse
import time
import sys
from pathlib import Path

from sentry.association import CenterInBoxRule, assign_ppe, owners
from sentry.classes import ClassNameError, class_ids
from sentry.cooldown import Cooldown
from sentry.logtime import log as clog
from sentry.smoothing import Smoother, Verdict

DEMO_MODEL = "yolov8n.pt"
DEMO_DEFAULT_ITEM = "backpack"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="ppe_detector.py",
        description="Detect people and check their PPE on a video stream.",
    )
    p.add_argument("--source", required=True, help="stream URL, webcam index (0) or video file")
    p.add_argument(
        "--rotate",
        type=int,
        choices=(0, 90, 180, 270),
        default=0,
        help="turn every frame clockwise by this many degrees, for a camera mounted sideways "
        "(e.g. 270 if the image arrives turned 90 degrees to the right)",
    )
    p.add_argument("--demo", action="store_true", help="prototype mode with COCO yolov8n.pt and a substitute object")
    p.add_argument(
        "--require",
        default=DEMO_DEFAULT_ITEM,
        help="demo only: COCO object(s) standing in for PPE, comma separated (default: backpack)",
    )
    p.add_argument("--model", help=f"YOLO weights (demo default: {DEMO_MODEL})")
    p.add_argument("--conf", type=float, default=0.4, help="minimum confidence (default: 0.4)")
    p.add_argument("--imgsz", type=int, default=640, help="inference image size (default: 640)")
    p.add_argument("--save-dir", type=Path, help="save the annotated frame of each alert here")
    p.add_argument("--cooldown", type=float, default=10.0, help="seconds between alerts for the same person (default: 10)")
    p.add_argument("--window", type=int, default=15, help="frames in the smoothing window (default: 15)")
    p.add_argument("--min-samples", type=int, default=5, help="samples needed before deciding (default: 5)")
    p.add_argument("--stats-interval", type=float, default=5.0, help="seconds between stats lines (default: 5)")
    p.add_argument("--show", action="store_true", help="show a window (needs a desktop, e.g. on the laptop)")
    p.add_argument("--web", action="store_true", help="serve the annotated stream in a web page")
    p.add_argument("--web-host", help="address for the web viewer (default: Tailscale IP, else 127.0.0.1)")
    p.add_argument("--web-port", type=int, default=8082, help="port for the web viewer (default: 8082)")
    p.add_argument(
        "--credential",
        action="store_true",
        help="identify each person by the matrícula on their Tec credential (OCR) before "
        "checking their PPE; with --db, record when they enter",
    )
    p.add_argument(
        "--credential-debug",
        action="store_true",
        help="with --credential: print the text OCR finds and save the images it read "
        "(credential_last.jpg and the last 20 in credential/, in --save-dir), "
        "to see why a card is not recognized",
    )
    p.add_argument(
        "--capture-url",
        default="auto",
        help="with --credential: where to get a full-resolution still of a held-up card "
        "(default: port 81 /capture of the --source camera; 'none' reads the stream frames instead)",
    )
    p.add_argument(
        "--db",
        metavar="DSN",
        help="write alerts and the live state to the lab-monitor PostgreSQL database, "
        "e.g. postgresql:///lab_monitor",
    )
    p.add_argument(
        "--db-map",
        metavar="ITEM=coat",
        help='which database item the required item stands for, e.g. "cell phone=coat" '
        "(an item called coat maps to itself)",
    )
    return p


def setup_demo(args):
    """Return (detector, required items, association rule)."""
    from sentry.inference import YoloDetector, load_model

    required = [r.strip() for r in args.require.split(",") if r.strip()]
    if not required:
        raise SystemExit("--require needs at least one object name")
    model = load_model(args.model or DEMO_MODEL)
    try:
        ids = class_ids(model.names, {"person": "person", **{r: r for r in required}})
    except ClassNameError as e:
        raise SystemExit(f"Error: {e}") from None
    ppe_classes = {ids[r]: r for r in required}
    detector = YoloDetector(model, ids["person"], model, ppe_classes, conf=args.conf, imgsz=args.imgsz)
    return detector, required, CenterInBoxRule()


def entrance(results, waiting=()) -> str | None:
    """May the identified people in view go in?

    PASS once every identified person wears their PPE, MISSING if any of them
    lacks something, CHECKING while the PPE is still being decided, None if
    nobody is identified (people waiting for their credential get their own
    messages).
    """
    verdicts = [r.verdict for t, r in results.items() if t not in waiting]
    if not verdicts:
        return None
    if Verdict.MISSING in verdicts:
        return "MISSING"
    if all(v is Verdict.OK for v in verdicts):
        return "PASS"
    return "CHECKING"


def status_payload(
    results, stats_line: str, waiting=(), card_seen=False, unregistered=None, taking_photo=False
) -> dict:
    return {
        "stats": stats_line,
        "card_seen": card_seen,
        "taking_photo": taking_photo,
        "unregistered": unregistered,
        "entrance": entrance(results, waiting),
        "people": [
            {
                "id": tid,
                "verdict": "SIN_CREDENCIAL" if tid in waiting else r.verdict.value,
                "missing": [] if tid in waiting else list(r.missing),
            }
            for tid, r in sorted(results.items())
        ],
    }


_last_card_log = [float("-inf")]
# When a card was first seen while someone was waiting to be identified (None: no card yet).
_card_since: list[float | None] = [None]


def _log_card(card, frame_width: int, every: float = 2.0) -> None:
    """Debug: how big the biggest card is and whether a still can be taken (every few seconds)."""
    from sentry.card import too_close, too_far

    now = time.monotonic()
    if now - _last_card_log[0] < every:
        return
    _last_card_log[0] = now
    why = ("too far, asking to bring it closer" if too_far(card, frame_width)
           else "too close, asking to move it back" if too_close(card, frame_width)
           else "readable, a still is taken once it is held still")
    clog(f"[credential] card at {card.width / frame_width:.0%} of the width: {why}")


def update_identities(
    identities, credential_reader, smoother, results, found, frame, db,
    debug=False, cards=(), trigger=None, still=None,
) -> list[int]:
    """Feed OCR reads, report arrivals and departures; return who still has to show a credential.

    With `still` (a function card, frame -> OCR job), a still is taken once
    `trigger` says a card is being held up; otherwise stream frames are read.
    """
    from sentry.credentials import assign_reads, check_read, find_matriculas, find_name

    for reads, persons in credential_reader.results():
        if debug:
            ids = [f"{m} ({r.score:.2f})" for r in reads for m in find_matriculas(r.text)]
            texts = [f"{r.text} ({r.score:.2f})" for r in reads]
            clog(f"[credential] OCR: {len(texts)} texts, matrículas {ids or 'none'}: {texts[:12]}")
        assigned = assign_reads(reads, persons)
        name = find_name(reads)
        if name:
            for track_id in assigned:
                identities.note_name(track_id, name)
        if debug and identities.roster is not None:
            for track_id, ids in assigned.items():
                for m, _ in ids:
                    counted, trusted = check_read(m, identities.name_of(track_id), identities.roster())
                    if counted is None:
                        clog(f"[credential] #{track_id}: {m} belongs to someone else (name on the card: {identities.name_of(track_id)}), ignored")
                    elif counted != m:
                        clog(f"[credential] #{track_id}: {m} read, but the name is {counted}'s: one digit misread")
                    elif m in identities.roster() and not trusted:
                        clog(f"[credential] #{track_id}: {m} no name to compare, another read is needed")
        for track_id, matricula in identities.add_reads(assigned).items():
            if db is not None and not db.is_registered(matricula):
                clog(f"[credential] #{track_id} showed {matricula}, which is not registered")
                identities.reject(track_id)
                db.unregistered(matricula)
                continue
            name = identities.name_of(track_id)
            took = "" if _card_since[0] is None else f", {time.monotonic() - _card_since[0]:.1f} s after the card was first seen"
            clog(f"[credential] #{track_id} identified as {matricula}" + (f" ({name})" if name else "") + took)
            _card_since[0] = None
            if db is not None:
                db.identified(track_id, matricula, name)
    for track_id, old in identities.rejoin(found.persons).items():
        if not identities.returned(track_id):  # a flickering tracker would log this every frame
            clog(f"[credential] #{track_id} is #{old} ({identities.identities[track_id]}) again")
        if db is not None:
            db.rejoined(track_id, old)
    for track_id, matricula in identities.forget_missing(smoother.tracked_ids).items():
        clog(f"[credential] #{track_id} ({matricula}) left")
        if db is not None:
            db.departed(track_id)
    waiting = identities.needs_credential(results)
    if not waiting:
        _card_since[0] = None
    elif cards and _card_since[0] is None:
        _card_since[0] = time.monotonic()
    if waiting and credential_reader.due():
        if still is None:
            credential_reader.submit(frame.copy(), found.persons)
        else:
            from sentry.card import too_close, too_far

            # Out of the lens's focus, or too small to read: wait until it is moved
            # (the live view tells the person which way).
            readable = [c for c in cards
                        if not too_close(c, frame.shape[1]) and not too_far(c, frame.shape[1])]
            if debug and cards:
                _log_card(cards[0], frame.shape[1])
            card = trigger.update(readable)
            if card is not None:
                if debug:
                    clog(f"[credential] card held still at {card.width / frame.shape[1]:.0%} of the width, taking a still")
                credential_reader.submit_job(still(card, frame), found.persons, photo=True)
    return waiting


def identify_typed(identities, db, track_id: int, text: str, waiting) -> tuple[bool, str]:
    """A matrícula typed in the web page for a person waiting to be identified: (accepted, message).

    For when the card cannot be read. It goes through the same checks as a
    read one: it must be registered (with --db) to be accepted.
    """
    from sentry.credentials import typed_matricula

    matricula = typed_matricula(text)
    if matricula is None:
        return False, "Matrícula no válida: A0 o L0 seguido de 7 dígitos"
    if track_id not in waiting:
        return False, f"#{track_id} ya no espera credencial (salió de la cámara o ya fue identificado)"
    if db is not None and not db.is_registered(matricula):
        clog(f"[credential] #{track_id}: {matricula} typed, not registered")
        return False, f"Matrícula {matricula} no registrada"
    name = identities.roster().get(matricula) if identities.roster is not None else None
    identities.identify(track_id, matricula)
    clog(f"[credential] #{track_id} identified as {matricula}" + (f" ({name})" if name else "") + ", typed by hand")
    if db is not None:
        db.identified(track_id, matricula, name)
    # The page is for students: no name, so typing matrículas does not reveal who they belong to.
    return True, f"Matrícula {matricula} registrada"


def run(args) -> None:
    import cv2

    from sentry.output import AlertDispatcher, StatsPrinter, annotate, on_violation
    from sentry.stream import LatestFrameReader

    if args.demo:
        detector, required, rule = setup_demo(args)
    else:
        raise SystemExit("Only --demo mode is available for now.")

    db = None
    if args.db:
        from sentry.database import DatabaseWriter, parse_db_map

        try:
            item_map = parse_db_map(args.db_map, required)
        except ValueError as e:
            raise SystemExit(f"Error: {e}") from None
        db = DatabaseWriter(args.db, item_map, credentials=args.credential).start()
        stands_for = ", ".join(f"{item} as {'+'.join(targets)}" for item, targets in item_map.items())
        print(f"[db] Writing to {args.db} ({stands_for})")
    elif args.db_map:
        raise SystemExit("--db-map needs --db")

    def violation(track_id, missing, frame, save_dir):
        photo = on_violation(track_id, missing, frame, save_dir)
        if db is not None:
            db.incident(track_id, missing, photo.resolve() if photo else None)
        return photo

    rotation = {
        90: cv2.ROTATE_90_CLOCKWISE,
        180: cv2.ROTATE_180,
        270: cv2.ROTATE_90_COUNTERCLOCKWISE,
    }.get(args.rotate)

    identities = credential_reader = trigger = still = None
    if args.credential:
        from sentry.card import CardTrigger, flatten_card
        from sentry.credentials import IdentityTracker
        from sentry.ocr import CredentialReader
        from sentry.still import capture_url, still_job

        on_image = None
        if args.credential_debug:
            debug_dir = args.save_dir or Path("out")
            debug_dir.mkdir(parents=True, exist_ok=True)

            history = debug_dir / "credential"
            history.mkdir(exist_ok=True)

            def on_image(image):
                cv2.imwrite(str(debug_dir / "credential_last.jpg"), image)
                # They show students' credentials: keep only the last few.
                cv2.imwrite(str(history / f"{time.strftime('%Y%m%d_%H%M%S')}.jpg"), image)
                for old in sorted(history.glob("*.jpg"))[:-20]:
                    old.unlink()

        identities = IdentityTracker(roster=db.roster if db is not None else None)
        credential_reader = CredentialReader(on_image=on_image, log=clog, timing=args.credential_debug).start()
        url = capture_url(args.source) if args.capture_url == "auto" else args.capture_url
        if url and url != "none":
            trigger = CardTrigger()
            log = clog if args.credential_debug else None

            def still(card, frame):
                height, width = frame.shape[:2]
                return still_job(url, card, (width, height), rotation, log=log, flatten=flatten_card)

            clog(f"[credential] Cards held up are read from full-resolution stills: {url}")
        clog("[credential] Each person must show their credential before their PPE is checked")

    smoother = Smoother(required, window=args.window, min_samples=args.min_samples)
    def person(track_id):
        # The tracker renumbers people; their matrícula stays the same.
        return identities.identities.get(track_id, track_id) if identities is not None else track_id

    alerts = AlertDispatcher(Cooldown(args.cooldown), args.save_dir, hook=violation, key=person)
    stats = StatsPrinter(args.stats_interval)

    hub = viewer = None
    if args.web:
        from sentry.web import FrameHub, WebViewer, resolve_host

        hub = FrameHub()
        try:
            viewer = WebViewer(hub, resolve_host(args.web_host), args.web_port).start()
        except OSError as e:
            raise SystemExit(f"Could not start the web viewer: {e}") from None

    print(f"[sentry] Mode: {'demo' if args.demo else 'real'} | required: {', '.join(required)}")
    reader = LatestFrameReader(args.source).start()
    seq = 0
    card_last_seen = float("-inf")
    try:
        while True:
            seq, frame = reader.read(seq)
            if frame is None:
                if reader.finished:
                    break
                continue
            if rotation is not None:
                frame = cv2.rotate(frame, rotation)  # ~1 ms; only analyzed frames are turned

            found = detector(frame)
            cards = []
            if identities is not None:
                from sentry.card import find_cards, without_card_faces

                cards = find_cards(frame)
                now = time.monotonic()
                if cards and now - card_last_seen > 3.0:  # log a card once, not every flicker
                    clog("[credential] Credential card detected")
                if cards:
                    card_last_seen = now
                if cards:  # the photo printed on a credential is not a person
                    found.persons = without_card_faces(found.persons, cards)
            observations = assign_ppe(found.persons, found.ppe, required, rule, frame.shape[0])
            results = smoother.update(observations)
            stats.update(found.inference_ms, results)

            waiting: list[int] = []
            if identities is not None:
                waiting = update_identities(
                    identities, credential_reader, smoother, results, found, frame, db,
                    debug=args.credential_debug, cards=cards, trigger=trigger, still=still,
                )
                if hub is not None:
                    for request in hub.typed_identities():
                        request.answer(*identify_typed(identities, db, request.track_id, request.text, waiting))
                        waiting = identities.needs_credential(results)
            if db is not None:
                db.live(results, unidentified=waiting)

            names = identities.identities if identities is not None else {}
            rejected = identities.recently_rejected() if identities is not None else None
            photo = credential_reader is not None and credential_reader.taking_photo()
            annotated = annotate(
                frame, found.persons, found.ppe, results,
                owners(found.persons, found.ppe, rule),
                header=f"{found.inference_ms:.0f} ms",
                waiting=waiting, names=names, cards=cards,
                card_read=bool(cards and results and not waiting),
                taking_photo=photo,
                unregistered=rejected,
            )
            # PPE is only judged once the person is identified.
            alerts({t: r for t, r in results.items() if t not in waiting}, annotated)
            if hub is not None:
                hub.publish(annotated, status_payload(results, stats.last_line, waiting, bool(cards), rejected, photo))
            if args.show:
                try:
                    cv2.imshow("Sentry", annotated)
                except cv2.error:
                    print("[sentry] --show needs OpenCV with GUI support and a desktop; disabling it")
                    args.show = False
                    continue
                if cv2.waitKey(1) & 0xFF in (ord("q"), 27):
                    break
    except KeyboardInterrupt:
        pass
    finally:
        print("[sentry] Stopping")
        reader.stop()
        if credential_reader is not None:
            credential_reader.stop()
        if db is not None:
            db.close()
        if viewer is not None:
            viewer.stop()
        if args.show:
            cv2.destroyAllWindows()


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    if not 1 <= args.min_samples <= args.window:
        sys.exit("--min-samples must be between 1 and --window")
    run(args)
