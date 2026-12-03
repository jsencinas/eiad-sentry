"""Train the coat model on the CPU, using more threads than Ultralytics' cap of 8.

    python tools/training/train.py --data datasets/coat_v3/data.yaml --name coat_v3

Start from yolov8s.pt (COCO), or pass --base with an earlier model's .pt
weights to fine-tune it. Keep the resulting runs/<name>/weights/best.pt: the
exported .tflite files cannot be trained further.
"""
import argparse
import os


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--data", required=True, help="data.yaml from build_dataset.py")
    p.add_argument("--name", required=True, help="run name, e.g. coat_v3")
    p.add_argument("--base", default="yolov8s.pt", help="weights to start from")
    p.add_argument("--project", default="runs", help="folder for the run")
    p.add_argument("--epochs", type=int, default=60)
    p.add_argument("--patience", type=int, default=15, help="stop after this many epochs without improving")
    p.add_argument("--imgsz", type=int, default=320, help="320 fits the whole model on the Coral")
    p.add_argument("--batch", type=int, default=16)
    p.add_argument("--threads", type=int, default=max(1, (os.cpu_count() or 2) - 2),
                   help="CPU threads (default: all but two)")
    args = p.parse_args()

    import torch

    # Ultralytics sets torch's thread count itself (at most 8): pin ours instead.
    set_threads = torch.set_num_threads
    torch.set_num_threads = lambda n: set_threads(args.threads)
    set_threads(args.threads)

    from ultralytics import YOLO

    YOLO(args.base).train(
        data=args.data, imgsz=args.imgsz, epochs=args.epochs, patience=args.patience,
        batch=args.batch, device="cpu", workers=8, project=os.path.abspath(args.project),
        name=args.name, exist_ok=True,
    )


if __name__ == "__main__":
    main()
