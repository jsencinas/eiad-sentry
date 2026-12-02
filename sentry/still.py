"""Full-resolution stills from the ESP32-CAM, to read credentials.

The camera firmware (CAM/) serves its stream on port 80 and, on port 81,
`/capture`: one 1600x1200 JPEG. The stream is too coarse to read a
matrícula; the still has 2.5 times the detail. Taking a still pauses the
stream for about half a second, so the detector only asks for one when a
card is being held up (see sentry/card.py).
"""

from __future__ import annotations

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


def still_job(
    url: str,
    card: Box,
    frame_size: tuple[int, int],
    rotation=None,
    fetch: Callable[[str], object] = fetch_still,
    log: Callable[[str], None] | None = None,
):
    """A CredentialReader job: fetch a still and return the card's area of it.

    frame_size: (width, height) of the analyzed stream frame. `rotation` is
    the cv2.rotate code the stream frames get, so the still is turned the
    same way and the card's position carries over.
    """

    def job():
        still = fetch(url)
        if rotation is not None:
            import cv2

            still = cv2.rotate(still, rotation)
        height, width = still.shape[:2]
        crop: Crop = crop_region(card, frame_size, (width, height))
        if log is not None:
            log(f"[credential] still {width}x{height}, card area {crop.x2 - crop.x1}x{crop.y2 - crop.y1}")
        return still[crop.y1 : crop.y2, crop.x1 : crop.x2], crop.to_frame

    return job
