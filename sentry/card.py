"""Spot a Tec credential in the stream and decide when to photograph it.

The stream (640x480) is too coarse to read the matrícula, so the detector
asks the camera for one full-resolution still (1600x1200) when a card is in
view, and reads only the card's area of it:

- `find_cards`: blue, card-shaped regions in a frame (OpenCV, imported lazily).
- `CardTrigger`: fires once a card has stayed still for a moment (a moving
  card blurs in a full-resolution shot), then waits before firing again.
- `flatten_card`: the card alone, cut out of the still and turned flat for OCR.
- `crop_region`: where the card is in the still, and how to map text found
  there back to stream coordinates (so it can be given to the right person).
- `without_card_faces`: drops "people" that are the photo printed on a card.

Everything but `find_cards` is pure Python and tested without OpenCV.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Callable, Sequence

from sentry.association import Box, Person

CARD_RATIO = 85.6 / 54.0  # ISO/IEC 7810 ID-1: every ID and bank card

# Tec credential blue in OpenCV HSV (H 0-180). V >= 70 leaves out navy
# clothes, which are the same hue but much darker.
BLUE_LOW = (95, 70, 70)
BLUE_HIGH = (125, 255, 255)


def card_shaped(width: float, height: float, tolerance: float = 0.3) -> bool:
    """True if a width x height rectangle (either orientation) has an ID card's proportions."""
    if width <= 0 or height <= 0:
        return False
    ratio = max(width, height) / min(width, height)
    return abs(ratio - CARD_RATIO) <= tolerance


def _gap(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> int:
    """Distance between two (x, y, w, h) rectangles, 0 if they touch or overlap."""
    dx = max(a[0] - (b[0] + b[2]), b[0] - (a[0] + a[2]), 0)
    dy = max(a[1] - (b[1] + b[3]), b[1] - (a[1] + a[3]), 0)
    return max(dx, dy)


def find_cards(frame, min_area: float = 0.01, min_fill: float = 0.45) -> list[Box]:
    """Blue card-shaped regions, biggest first, as upright boxes in frame coordinates."""
    import cv2

    boxes = []
    for hull in _card_hulls(frame, min_area, min_fill):
        x, y, bw, bh = cv2.boundingRect(hull)
        boxes.append(Box(float(x), float(y), float(x + bw), float(y + bh)))
    return sorted(boxes, key=lambda b: b.width * b.height, reverse=True)


def _card_hulls(frame, min_area: float = 0.01, min_fill: float = 0.45) -> list:
    """Outlines (convex hulls) of the blue card-shaped regions in a frame.

    The printed photo splits the card's blue in pieces (a big one and a thin
    border on the photo's side), so blue pieces close to a big one are joined
    before checking the shape.

    min_area: fraction of the frame a card must cover (a card across the room
    is unreadable anyway). min_fill: how much of the card's outline is blue
    (the photo and the fingers holding it are not).
    """
    import cv2
    import numpy as np

    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, np.array(BLUE_LOW, np.uint8), np.array(BLUE_HIGH, np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    frame_area = frame.shape[0] * frame.shape[1]
    pieces = [c for c in contours if cv2.contourArea(c) >= 0.0005 * frame_area]
    pieces.sort(key=cv2.contourArea, reverse=True)
    used = [False] * len(pieces)
    cards = []
    for i, seed in enumerate(pieces):
        if used[i] or cv2.contourArea(seed) < min_area * frame_area * 0.5:
            continue
        rect = cv2.boundingRect(seed)
        group = [seed]
        for j in range(i + 1, len(pieces)):
            if not used[j] and _gap(rect, cv2.boundingRect(pieces[j])) <= 0.35 * max(rect[2], rect[3]):
                group.append(pieces[j])
                used[j] = True
        area = sum(cv2.contourArea(c) for c in group)
        if area < min_area * frame_area:
            continue
        hull = cv2.convexHull(np.vstack(group))  # fills the photo and the notch left by a thumb
        (_, _), (w, h), _ = cv2.minAreaRect(hull)
        if not card_shaped(w, h) or area < min_fill * w * h:
            continue
        cards.append(hull)
    return cards


def _corners(points) -> list[tuple[float, float]]:
    """A rectangle's 4 corners as top-left, top-right, bottom-right, bottom-left, long side on top.

    The stream is already turned upright, so the card's text runs along its
    long side and the corner nearest the image's top-left is its top-left.
    """
    cx = sum(p[0] for p in points) / 4
    cy = sum(p[1] for p in points) / 4
    pts = sorted(points, key=lambda p: math.atan2(p[1] - cy, p[0] - cx))  # clockwise, y down
    start = min(range(4), key=lambda i: pts[i][0] + pts[i][1])
    pts = pts[start:] + pts[:start]

    if math.dist(pts[0], pts[1]) < math.dist(pts[0], pts[3]):  # held upright: turn it to lie flat
        pts = pts[1:] + pts[:1]
    return [(float(x), float(y)) for x, y in pts]


def flatten_card(image, min_width: int = 400, max_width: int = 1000):
    """The biggest card in `image`, cut out and turned flat; None if there is no card.

    Returns (card image, to_image), where to_image maps a box in the flat card
    back to `image` coordinates. Only the card is left, so text around it
    (a whiteboard, a shirt) is not read, and its lines become horizontal.
    The card keeps about its own size: enlarging it made the OCR worse.
    """
    import cv2
    import numpy as np

    hulls = _card_hulls(image)
    if not hulls:
        return None
    hull = max(hulls, key=cv2.contourArea)
    corners = _corners([tuple(p) for p in cv2.boxPoints(cv2.minAreaRect(hull))])
    long_side = math.dist(corners[0], corners[1])
    width = int(min(max(long_side, min_width), max_width))
    height = round(width / CARD_RATIO)
    flat = np.float32([[0, 0], [width, 0], [width, height], [0, height]])
    matrix = cv2.getPerspectiveTransform(np.float32(corners), flat)
    back = np.linalg.inv(matrix)
    card = cv2.warpPerspective(image, matrix, (width, height))

    def to_image(box: Box) -> Box:
        quad = np.float32([[[box.x1, box.y1]], [[box.x2, box.y1]], [[box.x2, box.y2]], [[box.x1, box.y2]]])
        pts = cv2.perspectiveTransform(quad, back).reshape(-1, 2)
        xs, ys = pts[:, 0], pts[:, 1]
        return Box(float(xs.min()), float(ys.min()), float(xs.max()), float(ys.max()))

    return card, to_image


@dataclass
class CardTrigger:
    """Fires when the biggest card has been held still for `hold` seconds.

    "Still" means its center moved less than `move` card widths and its width
    changed less than that fraction since the hold started. After firing it
    waits `cooldown` seconds (the still is being fetched and read meanwhile).
    """

    hold: float = 0.5
    move: float = 0.15
    cooldown: float = 2.0
    clock: Callable[[], float] = time.monotonic
    _anchor: Box | None = None
    _since: float = 0.0
    _last_fire: float = float("-inf")

    def update(self, cards: Sequence[Box]) -> Box | None:
        """Feed the cards seen in this frame; return the card to photograph, or None."""
        now = self.clock()
        if not cards:
            self._anchor = None
            return None
        card = cards[0]
        if self._anchor is None or not self._close(self._anchor, card):
            self._anchor, self._since = card, now
            return None
        if now - self._since >= self.hold and now - self._last_fire >= self.cooldown:
            self._last_fire = now
            self._anchor = None  # the next shot needs a new hold
            return card
        return None

    def _close(self, a: Box, b: Box) -> bool:
        (ax, ay), (bx, by) = a.center, b.center
        limit = self.move * a.width
        return abs(ax - bx) <= limit and abs(ay - by) <= limit and abs(a.width - b.width) <= limit


@dataclass(frozen=True)
class Crop:
    """The card's area in the still, and the way back to stream coordinates."""

    x1: int
    y1: int
    x2: int
    y2: int
    scale_x: float  # still pixels per stream pixel
    scale_y: float

    def to_frame(self, box: Box) -> Box:
        """A box found inside the crop, in stream (frame) coordinates."""
        return Box(
            (box.x1 + self.x1) / self.scale_x,
            (box.y1 + self.y1) / self.scale_y,
            (box.x2 + self.x1) / self.scale_x,
            (box.y2 + self.y1) / self.scale_y,
        )


def crop_region(
    card: Box, frame_size: tuple[int, int], still_size: tuple[int, int], margin: float = 0.25
) -> Crop:
    """Where `card` (stream coordinates) is in a still of `still_size`, with a margin.

    Sizes are (width, height) of the frame and the still, both already turned
    the same way. The margin keeps the text if the card moved a little
    between the stream frame and the still.
    """
    fw, fh = frame_size
    sw, sh = still_size
    sx, sy = sw / fw, sh / fh
    mx, my = card.width * margin, card.height * margin
    x1 = max(0, int((card.x1 - mx) * sx))
    y1 = max(0, int((card.y1 - my) * sy))
    x2 = min(sw, int((card.x2 + mx) * sx + 0.5))
    y2 = min(sh, int((card.y2 + my) * sy + 0.5))
    return Crop(x1, y1, x2, y2, sx, sy)


# The camera's lens was refocused for cards held about 20 cm away: a card
# filling 35-60 % of the frame's width read sharply (the matrícula at OCR
# confidence 1.00), one at 70 % was blurred, and at under 30 % its digits
# were too small (6 read as 8).
CARD_MIN_FRACTION = 0.3
CARD_MAX_FRACTION = 0.65


def too_close(card: Box, frame_width: float, max_fraction: float = CARD_MAX_FRACTION) -> bool:
    """True if the card is closer than the fixed-focus lens can focus."""
    return card.width > max_fraction * frame_width


def too_far(card: Box, frame_width: float, min_fraction: float = CARD_MIN_FRACTION) -> bool:
    """True if the card is too small in the frame to read its matrícula."""
    return card.width < min_fraction * frame_width


def without_card_faces(persons: Sequence[Person], cards: Sequence[Box], inside: float = 0.6) -> list[Person]:
    """Drop "people" that are mostly inside a card: the photo printed on the credential."""

    def overlap(p: Box, c: Box) -> float:
        w = min(p.x2, c.x2) - max(p.x1, c.x1)
        h = min(p.y2, c.y2) - max(p.y1, c.y1)
        area = p.width * p.height
        return (w * h) / area if w > 0 and h > 0 and area > 0 else 0.0

    return [p for p in persons if not any(overlap(p.box, c) >= inside for c in cards)]
