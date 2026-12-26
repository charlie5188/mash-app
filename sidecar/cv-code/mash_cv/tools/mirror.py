"""Check the iPhone layouts against real pictures.

capture  save the raw window, before any 16:9 mapping
analyze  find every known control in raw pictures and report where it is drawn
tap      tap or swipe at window fractions, then compare the picture before and after
"""
import argparse
import json
import sys
import time
from pathlib import Path

import cv2
import numpy as np

from mash_cv.core.config import ScreenConfig
from mash_cv.core.templates import TemplateLoadError, TemplateStore
from mash_cv.detection.mirror_scene import layout_matcher
from mash_cv.streaming.mirror import MirrorStream
from mash_cv.streaming.mirror_layout import CANVAS_HEIGHT, CANVAS_WIDTH, PhonePicture, choose_layout, load_layouts


def load_resources(servers: Path, server: str) -> tuple[ScreenConfig, TemplateStore]:
    store, settings = TemplateStore(), ScreenConfig()
    store.load_templates(str(servers / "shared/templates"), key_prefix="shared")
    store.load_templates(str(servers / server / "templates"), append=True)
    for index, name in enumerate(("shared", server)):
        result = settings.load_config(str(servers / name / "cv.json"), merge=index > 0)
        if not result["ok"]:
            raise SystemExit(result["error"])
    return settings, store


def controls(node, trail=()):
    """Every template and region in cv.json, with a readable name."""
    if isinstance(node, dict):
        if isinstance(node.get("template"), str) and isinstance(node.get("region"), dict):
            yield ".".join(trail), node
        for key, value in node.items():
            yield from controls(value, trail + (key,) if key not in ("variants", "elements", "main") else trail)
    elif isinstance(node, list):
        for value in node:
            yield from controls(value, trail)


def locate(picture: PhonePicture, settings: ScreenConfig, store: TemplateStore) -> list[dict]:
    """Slide each control along its own row. The offset that matches names its anchor."""
    found = []
    limit = picture.offset_x
    for name, spec in controls(settings.config.get("screens", {})):
        region = spec["region"]
        best = (0.0, 0)
        for dx in sorted({*range(0, limit + 1, 20), *range(0, -limit - 1, -20)}):
            x, y = picture.offset_x + dx, picture.offset_y
            canvas = picture.image[y:y + CANVAS_HEIGHT, x:x + CANVAS_WIDTH]
            try:
                result = store.match_template_region(
                    canvas, store.get_template(spec["template"]), region, 0.0, spec["template"],
                    spec.get("templateReferenceWidth"))
            except TemplateLoadError:
                break
            score = float(result.get("score", 0.0))
            # Prefer the smallest shift among equally good matches.
            if (round(score, 3), -abs(dx)) > (round(best[0], 3), -abs(best[1])):
                best = (score, dx)
        if best[0] >= max(0.8, float(spec.get("threshold", 0.8))):
            found.append({"control": name, "template": spec["template"], "score": round(best[0], 3),
                          "dx": best[1], "edge": round(picture.edge)})
    return sorted(found, key=lambda item: -item["score"])


def capture(args) -> None:
    stream = MirrorStream({"helperPath": args.helper, "layoutPath": args.layouts}, lambda *_: 0.0)
    stream.start()
    try:
        args.out.mkdir(parents=True, exist_ok=True)
        for index in range(args.count):
            if index:
                time.sleep(args.interval)
            frame = stream.get_raw_frame()
            if frame is None:
                raise SystemExit(stream.stopped_error)
            path = args.out / f"iphone-{time.strftime('%H%M%S')}-{index:03}.png"
            cv2.imencode(".png", frame)[1].tofile(path)
            print(path, f"{frame.shape[1]}x{frame.shape[0]}")
    finally:
        stream.stop()


def tap(args) -> None:
    stream = MirrorStream({"helperPath": args.helper, "layoutPath": args.layouts, "control": True},
                          lambda *_: 0.0)
    stream.start()
    try:
        before = stream.get_raw_frame()
        time.sleep(args.wait)
        idle = stream.get_raw_frame()
        end = args.to or args.at
        steps = 20 if args.to else 0
        points = [args.at] + [
            tuple(a + (b - a) * step / steps for a, b in zip(args.at, end)) for step in range(1, steps + 1)
        ] + [end]
        duration = 400 if args.to else 60
        events = [{"action": 0 if index == 0 else 1 if index == len(points) - 1 else 2,
                   "atMs": round(duration * index / (len(points) - 1))} for index in range(len(points))]
        stream.send_window_gesture(events, points)
        time.sleep(args.wait)
        after = stream.get_raw_frame()
        if before is None or idle is None or after is None or idle.shape != after.shape:
            raise SystemExit(stream.stopped_error)
        args.out.mkdir(parents=True, exist_ok=True)
        for name, frame in (("before", idle), ("after", after)):
            cv2.imencode(".png", frame)[1].tofile(args.out / f"tap-{name}.png")
        # Animated screens change on their own, so report that baseline too.
        print(json.dumps({"idleChange": round(float(cv2.absdiff(before, idle).mean()), 2),
                          "tapChange": round(float(cv2.absdiff(idle, after).mean()), 2)}))
    finally:
        stream.stop()


def analyze(args) -> None:
    settings, store = load_resources(args.servers, args.server)
    config = load_layouts(args.layouts)
    for path in args.images:
        # Transparency marks the window frame, so keep it.
        frame = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_UNCHANGED) if path.is_file() else None
        if frame is None:
            raise SystemExit(f"failed to read image: {path}")
        picture = PhonePicture(frame, config)
        layout, canvas = choose_layout(picture, config, layout_matcher(settings, store))
        report = {"image": str(path), "window": [picture.window_width, picture.window_height],
                  "scale": round(picture.scale, 3), "layout": layout.name,
                  "controls": locate(picture, settings, store)}
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if args.out:
            args.out.mkdir(parents=True, exist_ok=True)
            cv2.imencode(".png", canvas)[1].tofile(args.out / f"{path.stem}-{layout.name}.png")


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(required=True)
    grab = commands.add_parser("capture")
    grab.add_argument("--helper", required=True)
    grab.add_argument("--count", type=int, default=1)
    grab.add_argument("--interval", type=float, default=2.0)
    grab.set_defaults(run=capture)
    touch = commands.add_parser("tap")
    touch.add_argument("--helper", required=True)
    touch.add_argument("--at", required=True, nargs=2, type=float, metavar=("X", "Y"))
    touch.add_argument("--to", nargs=2, type=float, metavar=("X", "Y"))
    touch.add_argument("--wait", type=float, default=1.5)
    touch.set_defaults(run=tap)
    check = commands.add_parser("analyze")
    check.add_argument("images", nargs="+", type=Path)
    check.add_argument("--servers", required=True, type=Path, help="src-tauri/resources/servers")
    check.add_argument("--server", choices=("jp", "cn", "tw"), default="jp")
    check.set_defaults(run=analyze)
    for command, required in ((grab, True), (touch, True), (check, False)):
        command.add_argument("--out", type=Path, required=required)
        command.add_argument("--layouts", type=Path)
    args = parser.parse_args(argv)
    args.run(args)


if __name__ == "__main__":
    main(sys.argv[1:])
