"""Speaks the Swift helper's protocol. Gestures are recorded, never injected."""
import json
import os
import struct
import sys
import time

import cv2

mode, image_path, log_path = os.environ["FAKE_MIRROR"].split("|")


def packet(kind, body):
    sys.stdout.buffer.write(kind + struct.pack("<I", len(body)) + body)
    sys.stdout.buffer.flush()


def message(**value):
    packet(b"J", json.dumps(value).encode())


with open(log_path, "a") as log:
    log.write(json.dumps({"argv": sys.argv[1:]}) + "\n")
if mode == "denied":
    message(event="error", error="缺少「屏幕录制」权限")
    sys.exit(1)
frame = cv2.cvtColor(cv2.imread(image_path), cv2.COLOR_BGR2BGRA)
height, width = frame.shape[:2]
packet(b"F", struct.pack("<II", width, height) + frame.tobytes())
if mode == "vanish":
    time.sleep(0.3)
    message(event="error", error="找不到 iPhone 镜像窗口")
    sys.exit(1)
for line in sys.stdin:
    command = json.loads(line)
    with open(log_path, "a") as log:
        log.write(json.dumps(command) + "\n")
    message(event="alive")
    if mode == "covered":
        message(event="gesture", id=command["id"], ok=False, error="iPhone 镜像被「访达」遮挡")
    else:
        message(event="gesture", id=command["id"], ok=True)
