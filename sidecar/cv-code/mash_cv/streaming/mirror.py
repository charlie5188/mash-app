"""iPhone Mirroring as a device stream: 16:9 frames out, gestures back in."""
from __future__ import annotations

import base64
import threading
import time
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout

import cv2

from mash_cv.host.mirror_helper import MirrorHelper
from mash_cv.streaming.gesture import validate_events
from mash_cv.streaming.mirror_layout import (
    CANVAS_HEIGHT, CANVAS_WIDTH, CENTERED, LayoutConfig, Matcher, PhonePicture, choose_layout, load_layouts,
)
from mash_cv.streaming.protocol import FrameBuffer

_START_TIMEOUT = 12
_SILENCE_SECONDS = 5
_UNUSABLE_SECONDS = 5
_SETTLE_SECONDS = 0.12


def helper_command(cmd: dict, control: bool) -> list[str]:
    path = cmd.get("helperPath")
    if not path:
        raise ValueError("缺少 iPhone 镜像助手程序")
    command = [path, "serve"]
    if control:
        command.append("--control")
    if bundle := cmd.get("bundleId"):
        command += ["--bundle-id", bundle]
    return command


class MirrorStream(FrameBuffer):
    """Publishes raw window captures. The 16:9 canvas is built when a frame is read,
    so layout matching runs on the command thread and only for frames that matter."""

    source = "iphoneMirroring"
    stopped_error = "iPhone 镜像已停止"

    def __init__(self, cmd: dict, matcher: Matcher):
        super().__init__()
        self._command = helper_command(cmd, cmd.get("control") is True)
        self._control = cmd.get("control") is True
        self._config: LayoutConfig = load_layouts(cmd.get("layoutPath"))
        self._matcher = matcher
        self._helper: MirrorHelper | None = None
        self._stop = threading.Event()
        self._ready: Future = Future()
        self._gestures: dict[int, Future] = {}
        self._next_gesture = 1
        self._last_contact = None
        self._cached = (None, None, CENTERED, None)
        self._scale = 2.0
        self._unusable = None  # When the current series of unusable pictures began and was last read.
        self.display_id = 0

    # Lifecycle

    def start(self) -> tuple[int, int]:
        self._helper = MirrorHelper(self._command, self._on_frame, self._on_message, self._on_exit)
        try:
            self._ready.result(timeout=_START_TIMEOUT)
            # Reject a portrait phone now instead of on the first recognition.
            if self.get_latest_bgr() is None:
                raise RuntimeError(self.stopped_error)
        except FutureTimeout:
            self.stop()
            raise RuntimeError("iPhone 镜像没有返回画面，请确认手机已连接且窗口可见") from None
        except Exception:
            self.stop()
            raise
        self.width, self.height = CANVAS_WIDTH, CANVAS_HEIGHT
        return self.width, self.height

    def stop(self) -> None:
        self._stop.set()
        helper, self._helper = self._helper, None
        if helper is not None:
            helper.close()

    def is_alive(self) -> bool:
        return not self._stop.is_set()

    # Helper thread

    def _on_frame(self, frame) -> None:
        self._last_contact = time.monotonic()
        self._publish_frame(frame)
        if not self._ready.done():
            self._ready.set_result(None)

    def _on_message(self, message: dict) -> None:
        self._last_contact = time.monotonic()
        event = message.get("event")
        if event == "alive":
            # A still picture is current. Consumers waiting for a newer frame need to
            # see that, so publish the same pixels again under a new identity.
            with self._latest_lock:
                if self._latest_frame is not None:
                    self._publish_frame(self._latest_frame)
        elif event == "scale":
            self._scale = float(message.get("value") or 2.0)
        elif event == "gesture":
            with self._latest_lock:
                future = self._gestures.pop(message.get("id"), None)
            if future is not None:
                if message.get("ok") is True:
                    future.set_result(None)
                else:
                    future.set_exception(RuntimeError(message.get("error") or "iPhone 镜像点击失败"))
        elif event == "error":
            self._fail(message.get("error") or "iPhone 镜像采集失败")

    def _on_exit(self) -> None:
        self._fail("iPhone 镜像助手已退出，请重新连接")

    def _fail(self, message: str) -> None:
        with self._latest_lock:
            if self._stop.is_set():
                message = self.stopped_error
            else:
                self.stopped_error = message
                self._stop.set()
            self._latest_frame = None
            pending, self._gestures = list(self._gestures.values()), {}
            self._latest_lock.notify_all()
        error = RuntimeError(message)
        if not self._ready.done():
            self._ready.set_exception(error)
        for future in pending:
            future.set_exception(error)

    # Reading

    def _compose(self, frame):
        """Return the picture, its layout and canvas. Republished pixels are reused."""
        if frame is not self._cached[0]:
            picture = PhonePicture(frame, self._config, self._scale)
            layout, canvas = choose_layout(picture, self._config, self._matcher)
            self._cached = (frame, picture, layout, canvas)
        return self._cached[1:]

    def get_latest_snapshot(self):
        with self._latest_lock:
            if self._last_contact is not None and time.monotonic() - self._last_contact > _SILENCE_SECONDS:
                self._fail("iPhone 镜像长时间没有响应，请重新连接")
            frame = self._latest_frame
            if frame is None:
                return None, None
            meta = {"source": self.source, "streamId": self._stream_id, "frameId": self._frame_id,
                    "decodedAtMs": self._decoded_at_ms, "width": CANVAS_WIDTH, "height": CANVAS_HEIGHT}
        try:
            _, layout, canvas = self._compose(frame)
        except ValueError as exc:
            layout, canvas = self._cached[2:]
            if canvas is None or self._unusable_for_long():
                self._fail(str(exc))
                return None, None
            # The window turns while mirroring ends or restarts. The run is paused
            # shortly after, so keep the last picture of the game until then.
        else:
            self._unusable = None
        return canvas.copy(), dict(meta, layout=layout.name)

    def _unusable_for_long(self) -> bool:
        now = time.monotonic()
        first, last = self._unusable or (now, now)
        if now - last > 1:
            first = now  # Nobody was reading in between: the run was paused.
        self._unusable = (first, now)
        return now - first > _UNUSABLE_SECONDS

    def get_raw_frame(self):
        """The window as captured, for calibrating the layouts."""
        with self._latest_lock:
            return self._latest_frame

    def get_latest_bgr(self):
        return self.get_latest_snapshot()[0]

    def wait_for_new_snapshot(self, frame_id: int, timeout: float):
        deadline = time.monotonic() + timeout
        with self._latest_lock:
            while self._latest_frame is None or self._frame_id <= frame_id:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not self.is_alive():
                    return None, None
                self._latest_lock.wait(min(remaining, 0.05))
        # Matching layouts takes a while. Do not hold up the helper thread for it.
        return self.get_latest_snapshot()

    # Input

    def control_info(self) -> dict | None:
        if not self._control:
            return None
        return {"version": 1, "streamId": self._stream_id, "source": self.source}

    def send_touch(self, cmd: dict) -> None:
        if not self._control or cmd.get("streamId") != self._stream_id:
            raise ValueError("stale iPhone Mirroring stream session")
        if (cmd.get("width"), cmd.get("height")) != (CANVAS_WIDTH, CANVAS_HEIGHT):
            raise ValueError("iPhone Mirroring dimensions changed")
        events = cmd.get("events")
        validate_events(events, CANVAS_WIDTH, CANVAS_HEIGHT, self.source)
        # Fixed tap points assume the current screen, which may have changed since
        # the last recognition. Map them with the layout that is visible now.
        with self._latest_lock:
            frame = self._latest_frame
        if frame is None or not self.is_alive():
            raise RuntimeError(self.stopped_error)
        picture, layout, _ = self._compose(frame)
        points = picture.to_window([(event["x"], event["y"]) for event in events], layout)
        self.send_window_gesture(events, points)

    def send_window_gesture(self, events: list[dict], points: list[tuple[float, float]]) -> None:
        """Send a gesture whose points are fractions of the captured window."""
        future: Future = Future()
        with self._latest_lock:
            if self._stop.is_set() or self._helper is None:
                raise RuntimeError(self.stopped_error)
            gesture, self._next_gesture = self._next_gesture, self._next_gesture + 1
            self._gestures[gesture] = future
        self._helper.send({"cmd": "gesture", "id": gesture, "events": [
            {"action": event["action"], "x": x, "y": y, "atMs": event["atMs"]}
            for event, (x, y) in zip(events, points)
        ]})
        try:
            future.result(timeout=events[-1]["atMs"] / 1000 + 5)
        except FutureTimeout as exc:
            self._fail("iPhone 镜像点击超时，请重新连接")
            raise RuntimeError(self.stopped_error) from exc
        # Mirroring is a video stream: let pixels from before the touch drain.
        time.sleep(_SETTLE_SECONDS)


def snapshot(cmd: dict, matcher: Matcher) -> dict:
    stream = MirrorStream(dict(cmd, control=False), matcher)
    try:
        stream.start()
        frame = stream.get_latest_bgr()
    finally:
        stream.stop()
    if frame is None:
        raise RuntimeError(stream.stopped_error)
    ok, encoded = cv2.imencode(".png", frame)
    if not ok:
        raise RuntimeError("iPhone 镜像截图编码失败")
    return {"ok": True, "width": frame.shape[1], "height": frame.shape[0],
            "pngB64": base64.b64encode(encoded).decode("ascii")}
