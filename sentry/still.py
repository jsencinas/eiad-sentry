"""Full-resolution stills from the ESP32-CAM, to read credentials.

The camera firmware (CAM/) serves its stream on port 80 and, on port 81,
`/capture`: one 1600x1200 JPEG. The stream is too coarse to read a
matrícula; the still has 2.5 times the detail. Taking a still pauses the
stream for 1-2 seconds, so the detector only asks for one when a
card is being held up (see sentry/card.py).
"""

from __future__ import annotations

import time
from typing import Callable
from urllib.parse import urlsplit

from sentry.association import Box
from sentry.card import Crop, crop_region

CAPTURE_PORT = 81


def capture_url(source: str, port: int = CAPTURE_PORT) -> str | None:
    """The still URL of the camera that serves `source`, or None if it is not a camera URL."""
    parts = urlsplit(str(source))
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    return f"{parts.scheme}://{host}:{port}/capture"


def fetch_still(url: str, timeout: float = 8.0):
    """Download and decode one still (BGR image). Raises OSError if it fails."""
    import cv2
    import numpy as np
    from urllib.request import urlopen

    with urlopen(url, timeout=timeout) as response:
        data = response.read()
    image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise OSError(f"{url} did not return a JPEG image ({len(data)} bytes)")
    return image


MIN_BRIGHTNESS = 60  # mean 0-255 of the card's area; darker stills were unreadable
MAX_TRIES = 3


def _brightness(image) -> float:
    return float(image.mean())


def still_job(
    url: str,
    card: Box,
    frame_size: tuple[int, int],
    rotation=None,
    fetch: Callable[[str], object] = fetch_still,
    log: Callable[[str], None] | None = None,
    brightness: Callable[[object], float] = _brightness,
    tries: int = MAX_TRIES,
    flatten: Callable[[object], tuple[object, Callable[[Box], Box]] | None] | None = None,
):
    """A CredentialReader job: fetch a still and return the card's area of it.

    frame_size: (width, height) of the analyzed stream frame. `rotation` is
    the cv2.rotate code the stream frames get, so the still is turned the
    same way and the card's position carries over.

    The camera's exposure is not always settled when it takes a still, and a
    dark one cannot be read: up to `tries` stills are taken until the card's
    area is bright enough, and the brightest is kept.

    `flatten` (e.g. card.flatten_card) cuts the card itself out of that area
    and turns it flat, so only the card is read; if it finds no card, the
    whole area is read.
    """

    def one():
        start = time.perf_counter()
        still = fetch(url)
        fetched_ms = (time.perf_counter() - start) * 1000
        if rotation is not None:
            import cv2

            still = cv2.rotate(still, rotation)
        height, width = still.shape[:2]
        crop: Crop = crop_region(card, frame_size, (width, height))
        area = still[crop.y1 : crop.y2, crop.x1 : crop.x2]
        level = brightness(area)
        if log is not None:
            log(f"[credential] still {width}x{height}, card area {crop.x2 - crop.x1}x{crop.y2 - crop.y1}, "
                f"brightness {level:.0f}, downloaded in {fetched_ms:.0f} ms")
        return area, crop, level

    def job():
        best = None
        for _ in range(tries):
            area, crop, level = one()
            if best is None or level > best[2]:
                best = (area, crop, level)
            if level >= MIN_BRIGHTNESS:
                break
        area, crop = best[0], best[1]
        flat = flatten(area) if flatten is not None else None
        if flat is None:
            return area, crop.to_frame
        card, to_area = flat
        return card, lambda box: crop.to_frame(to_area(box))

    return job
