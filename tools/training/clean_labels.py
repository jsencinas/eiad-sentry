"""Clean automatic labels: one fitted box per coat, and only coats on people.

- When a coat box mostly contains another coat box (YOLO-World often adds a
  whole-body box around the fitted one), the larger box is dropped.
- A coat box that does not overlap any person box is dropped (e.g. one on a
  whiteboard or a white wall).

    python tools/training/clean_labels.py datasets/labels/auto/labels datasets/labels/clean
"""
import argparse
import glob
import os

PERSON, COAT = "0", "1"


def xyxy(row):
    x, y, w, h = map(float, row[1:5])
    return x - w / 2, y - h / 2, x + w / 2, y + h / 2


def area(a):
    return max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])


def intersection(a, b):
    return area((max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])))


def clean(rows, nested=0.7, on_person=0.3):
    """Rows of one label file -> (rows to keep, {"nested": n, "no_person": n} dropped)."""
    persons = [xyxy(r) for r in rows if r[0] == PERSON]
    coats = [(r, xyxy(r)) for r in rows if r[0] == COAT]
    keep, dropped = [r for r in rows if r[0] == PERSON], {"nested": 0, "no_person": 0}
    for row, box in coats:
        if any(other is not box and area(box) > area(other) > 0
               and intersection(box, other) / area(other) > nested for _, other in coats):
            dropped["nested"] += 1
        elif area(box) == 0 or not any(intersection(box, p) / area(box) > on_person for p in persons):
            dropped["no_person"] += 1
        else:
            keep.append(row)
    return keep, dropped


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("labels", help="folder of YOLO label files from autolabel.py")
    p.add_argument("out", help="folder for the cleaned label files")
    args = p.parse_args()

    os.makedirs(args.out, exist_ok=True)
    total = {"nested": 0, "no_person": 0}
    for f in sorted(glob.glob(f"{args.labels}/*.txt")):
        with open(f) as src:
            rows = [line.split() for line in src.read().split("\n") if line.strip()]
        keep, dropped = clean(rows)
        for k in total:
            total[k] += dropped[k]
        with open(f"{args.out}/{os.path.basename(f)}", "w") as out:
            out.write("\n".join(" ".join(r) for r in keep))
    print(f"dropped {total['nested']} whole-body coat boxes and {total['no_person']} coat boxes on nobody")


if __name__ == "__main__":
    main()
