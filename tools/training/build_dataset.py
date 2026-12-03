"""Build a YOLO dataset from labeled frames: earlier labels plus new ones.

Images are symlinked from the raw folder, labels copied. Every frame of the
earlier dataset goes to training. Of each new session, one frame in
--val-every is held out for validation, so the new model is measured on the
new conditions (frames are 1 s apart, so these are close to training frames:
a sanity check, not an independent test).

    python tools/training/build_dataset.py --raw datasets/raw \
        --old-labels datasets/coat_v2/labels/train \
        --new-labels datasets/labels/clean --new-prefix room2_ \
        --out datasets/coat_v3
"""
import argparse
import glob
import os
import shutil


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--raw", required=True, help="folder with one subfolder of frames per session")
    p.add_argument("--old-labels", help="label files of the earlier dataset (all go to training)")
    p.add_argument("--new-labels", required=True, help="label files of the new sessions")
    p.add_argument("--new-prefix", required=True, help="the new sessions' folder names start with this")
    p.add_argument("--out", required=True, help="dataset folder to create (replaced if it exists)")
    p.add_argument("--val-every", type=int, default=7, help="hold out one new frame in this many")
    p.add_argument("--names", default="person,coat", help="class names, in label order")
    args = p.parse_args()

    out = os.path.abspath(args.out)
    shutil.rmtree(out, ignore_errors=True)
    for kind in ("images", "labels"):
        for split in ("train", "val"):
            os.makedirs(f"{out}/{kind}/{split}")

    def add(image, label, split):
        stem = os.path.basename(image)[:-4]
        os.symlink(os.path.abspath(image), f"{out}/images/{split}/{stem}.jpg")
        shutil.copy(label, f"{out}/labels/{split}/{stem}.txt")

    counts = {"old": 0, "train": 0, "val": 0}
    for label in sorted(glob.glob(f"{args.old_labels}/*.txt")) if args.old_labels else []:
        stem = os.path.basename(label)[:-4]
        images = glob.glob(f"{args.raw}/*/{stem}.jpg")
        if len(images) != 1:
            raise SystemExit(f"{stem}: expected one frame in {args.raw}, found {len(images)}")
        add(images[0], label, "train")
        counts["old"] += 1
    for session in sorted(d for d in os.listdir(args.raw) if d.startswith(args.new_prefix)):
        for i, image in enumerate(sorted(glob.glob(f"{args.raw}/{session}/*.jpg"))):
            label = f"{args.new_labels}/{os.path.basename(image)[:-4]}.txt"
            split = "val" if i % args.val_every == args.val_every // 2 else "train"
            add(image, label, split)
            counts[split] += 1

    names = "".join(f"  {i}: {n.strip()}\n" for i, n in enumerate(args.names.split(",")))
    with open(f"{out}/data.yaml", "w") as f:
        f.write(f"path: {out}\ntrain: images/train\nval: images/val\nnames:\n{names}")
    print(f"earlier: {counts['old']} train | new: {counts['train']} train, {counts['val']} val -> {out}/data.yaml")


if __name__ == "__main__":
    main()
