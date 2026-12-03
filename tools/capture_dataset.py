"""Record training frames from the camera stream for a set time.

Saves a frame every --every seconds, rotated like the detector sees it, and
skips frames almost identical to the last one saved (someone standing still).
Stop the detector first: the ESP32-CAM serves one stream well, not two.

    python tools/capture_dataset.py --source http://CAM_IP/stream \
        --out datasets/raw/coat_front --minutes 2 --rotate 270 --countdown 10
"""
import argparse
import time
from pathlib import Path

import cv2
import numpy as np

ROTATIONS = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}


def changed(frame, last, threshold):
    """Mean difference of small grey copies, 0-255."""
    if last is None:
        return True
    a = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (64, 64)).astype(np.int16)
    b = cv2.resize(cv2.cvtColor(last, cv2.COLOR_BGR2GRAY), (64, 64)).astype(np.int16)
    return np.abs(a - b).mean() >= threshold


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--source", required=True)
    p.add_argument("--out", required=True, help="folder for the frames (one per session)")
    p.add_argument("--minutes", type=float, default=2.0)
    p.add_argument("--every", type=float, default=1.0, help="seconds between saved frames")
    p.add_argument("--rotate", type=int, choices=[0, 90, 180, 270], default=0)
    p.add_argument("--countdown", type=int, default=10)
    p.add_argument("--min-change", type=float, default=4.0,
                   help="skip a frame whose mean difference from the last saved one is below this")
    args = p.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    cap = cv2.VideoCapture(args.source)
    if not cap.isOpened():
        raise SystemExit(f"Could not open {args.source}")

    for left in range(args.countdown, 0, -1):
        print(f"Starting in {left}...", flush=True)
        end = time.monotonic() + 1
        while time.monotonic() < end:
            cap.read()  # keep the stream fresh
    print("Recording", flush=True)

    start = time.monotonic()
    stop = start + args.minutes * 60
    next_save, last, saved, skipped, last_report = start, None, 0, 0, start
    while time.monotonic() < stop:
        ok, frame = cap.read()
        if not ok:
            print("Frame lost, reconnecting", flush=True)
            cap.release()
            time.sleep(1)
            cap = cv2.VideoCapture(args.source)
            continue
        now = time.monotonic()
        if now < next_save:
            continue
        next_save = now + args.every
        if args.rotate:
            frame = cv2.rotate(frame, ROTATIONS[args.rotate])
        if not changed(frame, last, args.min_change):
            skipped += 1
            continue
        cv2.imwrite(str(out / f"{out.name}_{time.strftime('%Y%m%d_%H%M%S')}_{saved:04d}.jpg"), frame)
        last, saved = frame, saved + 1
        if now - last_report >= 15:
            print(f"{now - start:.0f} s: {saved} saved, {skipped} too similar", flush=True)
            last_report = now
    cap.release()
    print(f"Done: {saved} frames in {out}, {skipped} skipped as too similar", flush=True)


if __name__ == "__main__":
    main()
