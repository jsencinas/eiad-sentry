#!/usr/bin/env bash
# Export trained weights for the Pi: a Coral Edge TPU model and a CPU fallback.
#
#     tools/training/export_edgetpu.sh runs/coat_v3/weights/best.pt datasets/coat_v3/data.yaml coat_v3
#
# Runs in Docker (python:3.11-slim): Ultralytics quantizes the model to 8 bits,
# calibrated on the dataset, then compiles it for the Edge TPU. Google retired
# its Coral apt repository in December 2026; since then Ultralytics downloads
# its own copy of Google's edgetpu-compiler 16.0 (x86-64 Linux only), inside
# the container. Takes 20-40 minutes on a laptop CPU: let it finish, the class
# names are written into the models at the very end.
#
# Writes to the weights' folder:
#   <name>_320_edgetpu.tflite  for the Coral  (detector.sh)
#   <name>_320_cpu.tflite      without the Coral (detector-cpu.sh)
set -euo pipefail

if [ $# -ne 3 ]; then
    echo "usage: $0 WEIGHTS.pt DATA.yaml NAME" >&2
    exit 2
fi
weights=$(realpath "$1")
data=$(realpath "$2")
name=$3
dataset=$(dirname "$data")
raw=$(realpath "$dataset/../raw")  # the dataset's images are symlinks into datasets/raw
work=$(dirname "$weights")
stem=$(basename "$weights" .pt)
imgsz=320

# Host networking: works even when Docker's bridge network cannot start
# (e.g. after a kernel update, until the machine restarts).
docker run --rm --network host \
    -v "$work:/work" -v "$dataset:$dataset:ro" -v "$raw:$raw:ro" \
    -e WEIGHTS="/work/$stem.pt" -e DATA="$data" -e IMGSZ="$imgsz" \
    python:3.11-slim bash -c '
set -e
apt-get update -qq && apt-get install -y -qq libgl1 libglib2.0-0 >/dev/null
pip install -q --root-user-action=ignore "ultralytics==8.4.219"
cd /work
yolo export model="$WEIGHTS" format=edgetpu imgsz="$IMGSZ" data="$DATA"
chmod -R a+rwX /work
'

saved="$work/${stem}_saved_model"
cp "$saved/${stem}_full_integer_quant_edgetpu.tflite" "$work/${name}_${imgsz}_edgetpu.tflite"
cp "$saved/${stem}_full_integer_quant.tflite" "$work/${name}_${imgsz}_cpu.tflite"
ls -l "$work/${name}_${imgsz}_edgetpu.tflite" "$work/${name}_${imgsz}_cpu.tflite"
