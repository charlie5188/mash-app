"""Owns the macOS helper that captures the iPhone Mirroring window."""
from __future__ import annotations

import json
import struct
import subprocess
import threading
from typing import Callable

import numpy as np

from mash_cv.host.process import clean_external_env

_MAX_PACKET = 256 * 1024 * 1024


class MirrorHelper:
    """Reads packets on its own thread. Callbacks run there and must not block."""

    def __init__(self, command: list[str], on_frame: Callable[[np.ndarray], None],
                 on_message: Callable[[dict], None], on_exit: Callable[[], None]):
        self._on_frame, self._on_message, self._on_exit = on_frame, on_message, on_exit
        self._write_lock = threading.Lock()
        self._process = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=clean_external_env(),
        )
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def send(self, message: dict) -> None:
        with self._write_lock:
            self._process.stdin.write(json.dumps(message).encode() + b"\n")
            self._process.stdin.flush()

    def close(self) -> None:
        # Closing stdin lets a gesture in progress lift the button before exit.
        with self._write_lock:
            try:
                self._process.stdin.close()
            except OSError:
                pass
        try:
            self._process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait(timeout=2)
        if self._reader is not threading.current_thread():
            self._reader.join(timeout=2)
        self._process.stdout.close()

    def _exactly(self, size: int) -> bytes | None:
        data = self._process.stdout.read(size)
        return data if len(data) == size else None

    def _read(self) -> None:
        try:
            while header := self._exactly(5):
                kind, size = header[:1], struct.unpack("<I", header[1:])[0]
                if size > _MAX_PACKET or (body := self._exactly(size)) is None:
                    break
                if kind == b"J":
                    self._on_message(json.loads(body))
                elif kind == b"F":
                    width, height = struct.unpack_from("<II", body)
                    if size != 8 + width * height * 4:
                        break
                    self._on_frame(np.frombuffer(body, np.uint8, offset=8).reshape(height, width, 4))
        except (OSError, ValueError, KeyError) as exc:
            self._on_message({"event": "error", "error": f"iPhone 镜像助手数据错误: {exc}"})
        finally:
            self._on_exit()
