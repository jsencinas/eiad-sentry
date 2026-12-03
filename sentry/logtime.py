"""Timestamped log lines, to measure how long each step takes on the Pi.

`timestamped("[credential] OCR: ...")` -> "[credential] 15:04:53.755 OCR: ...".
The time goes after the leading tag, so `grep "^\\[credential\\]"` still works.
"""

from __future__ import annotations

from datetime import datetime


def timestamped(message: str, now: datetime | None = None) -> str:
    """The message with the wall-clock time (to the millisecond) after its leading [tag]."""
    stamp = (now or datetime.now()).strftime("%H:%M:%S.%f")[:-3]
    if message.startswith("[") and "] " in message:
        tag, rest = message.split("] ", 1)
        return f"{tag}] {stamp} {rest}"
    return f"{stamp} {message}"


def log(message: str) -> None:
    """Print a timestamped line, flushed so it lands in the log file right away."""
    print(timestamped(message), flush=True)
