"""Label recorded frames automatically: people with COCO YOLOv8s, coats with YOLO-World.

Every person and every coat found is kept, so several people per frame work.
Sessions whose folder name contains "no_coat" get no coat boxes. Writes one
YOLO label file per frame and one preview sheet per session (people in blue,
coats in green) to check by eye before training.

    python tools/training/autolabel.py datasets/raw datasets/labels/auto --prefix room2_

Then run clean_labels.py on the output: YOLO-World often adds a whole-body box
around the fitted coat box.
"""
import argparse
import glob
import os

import cv2
import numpy as np
from ultralytics import YOLO, YOLOWorld


def boxes(result, cls=None):
    b = result.boxes
    return [(xyxy, s) for xyxy, c, s in zip(b.xyxy.tolist(), b.cls.tolist(), b.conf.tolist())
            if cls is None or int(c) == cls]


def yolo_line(cls, box, w, h):
    x1, y1, x2, y2 = box
    return f"{cls} {(x1 + x2) / 2 / w:.6f} {(y1 + y2) / 2 / h:.6f} {(x2 - x1) / w:.6f} {(y2 - y1) / h:.6f}"


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("raw", help="folder with one subfolder of .jpg frames per recording session")
    p.add_argument("out", help="output folder: labels/ and preview/ are written inside")
    p.add_argument("--prefix", default="", help="only label sessions whose name starts with this")
    p.add_argument("--person-conf", type=float, default=0.35)
    p.add_argument("--coat-conf", type=float, default=0.15)
    p.add_argument("--coat-prompt", default="white lab coat", help="what YOLO-World looks for")
    args = p.parse_args()

    os.makedirs(f"{args.out}/labels", exist_ok=True)
    os.makedirs(f"{args.out}/preview", exist_ok=True)
    coco = YOLO("yolov8s.pt")
    world = YOLOWorld("yolov8s-worldv2.pt")
    world.set_classes([args.coat_prompt])

    for session in sorted(s for s in os.listdir(args.raw) if s.startswith(args.prefix)):
        files = sorted(glob.glob(f"{args.raw}/{session}/*.jpg"))
        if not files:
            continue
        tiles, n_coat, n_person = [], 0, 0
        for f in files:
            img = cv2.imread(f)
            h, w = img.shape[:2]
            persons = boxes(coco(img, conf=args.person_conf, verbose=False)[0], 0)
            coats = [] if "no_coat" in session else boxes(world(img, conf=args.coat_conf, verbose=False)[0])
            lines = [yolo_line(0, b, w, h) for b, _ in persons] + [yolo_line(1, b, w, h) for b, _ in coats]
            for (x1, y1, x2, y2), _ in persons:
                cv2.rectangle(img, (int(x1), int(y1)), (int(x2), int(y2)), (255, 0, 0), 3)
            for (x1, y1, x2, y2), s in coats:
                cv2.rectangle(img, (int(x1), int(y1)), (int(x2), int(y2)), (0, 200, 0), 3)
                cv2.putText(img, f"{s:.2f}", (int(x1) + 4, int(y1) + 30), 0, 1, (0, 200, 0), 2)
            n_coat += bool(coats)
            n_person += bool(persons)
            with open(f"{args.out}/labels/{os.path.basename(f)[:-4]}.txt", "w") as out:
                out.write("\n".join(lines))
            tile = cv2.resize(img, (120, 160))
            cv2.putText(tile, os.path.basename(f)[-8:-4], (2, 155), 0, 0.4, (0, 255, 255), 1)
            tiles.append(tile)
        while len(tiles) % 12:
            tiles.append(np.zeros_like(tiles[0]))
        rows = [np.hstack(tiles[i:i + 12]) for i in range(0, len(tiles), 12)]
        cv2.imwrite(f"{args.out}/preview/{session}.jpg", np.vstack(rows))
        print(f"{session}: {len(files)} frames, person in {n_person}, coat in {n_coat}", flush=True)


if __name__ == "__main__":
    main()
