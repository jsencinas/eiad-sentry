"""Read credentials with OCR in a background thread.

OCR takes about 1 s per frame on the Pi's CPU (the Coral keeps doing the
detection meanwhile), so it never runs in the detection loop:

- the loop `submit()`s a frame, plus the people in it, at most once per
  `interval` and only while someone still has to show their credential;
  or it `submit_job()`s a function that fetches a better image (the camera's
  full-resolution still), which then also runs in the worker;
- the worker reads the newest submitted frame and drops older ones;
- the loop picks up finished reads with `results()`.

The OCR engine is RapidOCR (pip install rapidocr onnxruntime), loaded in the
worker the first time it is needed. Tests pass their own `engine`.
"""

from __future__ import annotations

import threading
import time
from typing import Callable, Sequence

from sentry.association import Box, Person
from sentry.credentials import TextRead

Engine = Callable[[object], list[TextRead]]
# A job returns the image to read and how to map its boxes back to the stream frame.
Job = Callable[[], tuple[object, Callable[[Box], Box]]]


def _same_frame(box: Box) -> Box:
    return box


# Text detection thresholds, lower than RapidOCR's defaults (0.3 / 0.5): the
# camera's soft, low-contrast print is otherwise not detected as text at all.
OCR_PARAMS = {"Det.thresh": 0.15, "Det.box_thresh": 0.3, "Det.unclip_ratio": 2.0}


def enhance(image):
    """Grayscale, local contrast (CLAHE) and sharpening: makes a camera's soft print readable.

    On a real still of a credential, RapidOCR read nothing from the plain
    image and the full name and matrícula after this.
    """
    import cv2

    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    gray = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8)).apply(gray)
    blurred = cv2.GaussianBlur(gray, (0, 0), 3)
    sharp = cv2.addWeighted(gray, 2.5, blurred, -1.5, 0)
    return cv2.cvtColor(sharp, cv2.COLOR_GRAY2BGR)


def rapidocr_engine() -> Engine:
    """Build the RapidOCR engine: image -> text pieces with their boxes."""
    try:
        from rapidocr import RapidOCR
    except ImportError:
        raise SystemExit(
            '--credential needs OCR: pip install onnxruntime && pip install --no-deps rapidocr '
            "(see the README for its other dependencies)"
        ) from None
    ocr = RapidOCR(params=OCR_PARAMS)

    def read(image) -> list[TextRead]:
        out = ocr(enhance(image))
        if out.boxes is None or out.txts is None:
            return []
        reads = []
        scores = out.scores if out.scores is not None else [1.0] * len(out.txts)
        for quad, text, score in zip(out.boxes, out.txts, scores):
            xs = [float(p[0]) for p in quad]
            ys = [float(p[1]) for p in quad]
            reads.append(TextRead(str(text), Box(min(xs), min(ys), max(xs), max(ys)), float(score)))
        return reads

    return read


class CredentialReader:
    """Runs OCR on the newest submitted frame, off the detection loop."""

    def __init__(
        self,
        interval: float = 1.0,
        engine_factory: Callable[[], Engine] = rapidocr_engine,
        clock: Callable[[], float] = time.monotonic,
        log: Callable[[str], None] = print,
        on_image: Callable[[object], None] | None = None,
        timing: bool = False,
        timer: Callable[[], float] = time.perf_counter,
    ) -> None:
        """on_image: called with each image right before OCR reads it (for debugging).

        timing: log how long each job took to produce its image (the still's
        download) and how long OCR took on it.
        """
        self.interval = interval
        self._on_image = on_image
        self._engine_factory = engine_factory
        self._clock = clock
        self._log = log
        self._timing = timing
        self._timer = timer
        self._cond = threading.Condition()
        self._job: tuple[Job, list[Person]] | None = None
        self._done: list[tuple[list[TextRead], list[Person]]] = []
        self._busy = False
        self._photo = False  # a still is being taken: the card must not move
        self._last_submit = float("-inf")
        self._stop = False
        self._thread: threading.Thread | None = None

    def start(self) -> "CredentialReader":
        self._thread = threading.Thread(target=self._run, name="credential-ocr", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        with self._cond:
            self._stop = True
            self._cond.notify_all()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def due(self) -> bool:
        """True when a new frame may be submitted (rate limit, and no OCR in progress)."""
        with self._cond:
            return not self._busy and self._job is None and self._clock() - self._last_submit >= self.interval

    def submit(self, frame, persons: Sequence[Person]) -> None:
        """Queue a frame for OCR (replaces any frame still waiting)."""
        self.submit_job(lambda: (frame, _same_frame), persons)

    def submit_job(self, job: Job, persons: Sequence[Person], photo: bool = False) -> None:
        """Queue a job that produces the image to read, run in the worker (replaces any waiting job).

        photo: the job takes a still with the camera; `taking_photo()` is True
        until it has the image.
        """
        with self._cond:
            self._job = (job, list(persons))
            self._photo = photo
            self._last_submit = self._clock()
            self._cond.notify_all()

    def taking_photo(self) -> bool:
        """True from a still's submission until its image arrives (the card must be held still)."""
        with self._cond:
            return self._photo

    def results(self) -> list[tuple[list[TextRead], list[Person]]]:
        """Finished reads since the last call: (text pieces, people in that frame)."""
        with self._cond:
            done, self._done = self._done, []
        return done

    def run_once(self, engine: Engine) -> bool:
        """Process the waiting frame, if any (used by the worker and by tests)."""
        with self._cond:
            job, self._job = self._job, None
            self._busy = job is not None
        if job is None:
            return False
        make_image, persons = job
        try:
            start = self._timer()
            try:
                image, to_frame = make_image()
            finally:
                with self._cond:
                    self._photo = False
            ready = self._timer()
            if self._on_image is not None:
                self._on_image(image)
            read_start = self._timer()
            reads = [TextRead(r.text, to_frame(r.box), r.score, r.box) for r in engine(image)]
            if self._timing:
                done = self._timer()
                self._log(f"[credential] image ready in {(ready - start) * 1000:.0f} ms, "
                          f"OCR took {(done - read_start) * 1000:.0f} ms")
        except Exception as e:  # noqa: BLE001 - a bad frame or a failed fetch must not stop the reader
            self._log(f"[credential] OCR failed: {e}")
            reads = []
        with self._cond:
            self._done.append((reads, persons))
            self._busy = False
        return True

    def _run(self) -> None:
        engine = self._engine_factory()
        self._log("[credential] OCR ready")
        while True:
            with self._cond:
                while self._job is None and not self._stop:
                    self._cond.wait()
                if self._stop:
                    return
            self.run_once(engine)
