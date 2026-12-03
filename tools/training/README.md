# Training the coat model

How `coat_v3` was made, to repeat it when the lab changes (new room, lighting, people). Photos, labels and weights stay out of git: they show students.

Run everything from the repository root, on an x86-64 Linux laptop with Docker, in the project's `.venv`.

## 1. Record frames (on the Pi)

Stop the detector first: the ESP32-CAM serves one stream well, not two. One folder per session; the name says what is in it, and `no_coat` in the name means nobody wears a coat.

```bash
python tools/capture_dataset.py --source http://ESP32_IP/stream --rotate 270 --countdown 10 \
    --minutes 3 --out datasets/raw/room2_p1_no_coat
```

Vary people, open and closed coats, distance and background. About one frame per second is saved. Copy the sessions to the laptop with `rsync` (run from the laptop).

## 2. Label automatically

```bash
python tools/training/autolabel.py datasets/raw datasets/labels/auto --prefix room2_
python tools/training/clean_labels.py datasets/labels/auto/labels datasets/labels/clean
```

People come from COCO YOLOv8s, coats from YOLO-World ("white lab coat"). The cleanup drops the whole-body boxes YOLO-World adds around fitted coat boxes, and coat boxes on nobody. Look at `datasets/labels/auto/preview/` before training: a coat missed or a box on a wall is learned as it is.

## 3. Build the dataset

```bash
python tools/training/build_dataset.py --raw datasets/raw \
    --old-labels datasets/coat_v2/labels/train \
    --new-labels datasets/labels/clean --new-prefix room2_ --out datasets/coat_v3
```

Keeps every earlier frame for training and holds out one new frame in seven to measure the new conditions.

## 4. Train

```bash
python tools/training/train.py --data datasets/coat_v3/data.yaml --name coat_v3 [--base models/coat_v3/coat_v3.pt]
```

About 3 minutes per round for ~2,000 frames on a 20-thread laptop CPU. It stops by itself after 15 rounds without improving; `runs/coat_v3/weights/best.pt` is the best round. **Keep `best.pt`** (copy it to `models/` on the laptop and the Pi): the exported `.tflite` files cannot be trained further. `--base` fine-tunes an earlier model instead of starting from COCO.

## 5. Export for the Pi

```bash
tools/training/export_edgetpu.sh runs/coat_v3/weights/best.pt datasets/coat_v3/data.yaml coat_v3
```

10-15 minutes with the CPU free; let it finish (the class names are written at the very end). It writes `coat_v3_320_edgetpu.tflite` (Coral) and `coat_v3_320_cpu.tflite` next to the weights. Google retired the Coral compiler's apt repository in December 2026; Ultralytics fetches its copy of compiler 16.0 inside the container.

## 6. Deploy

Copy both `.tflite` files to `models/` on the Pi and point the detector's start script at them. Keep the previous model's script as the way back.
