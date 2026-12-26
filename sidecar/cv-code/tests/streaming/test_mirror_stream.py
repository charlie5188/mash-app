import json
import sys
from dataclasses import replace
from pathlib import Path

import cv2
import numpy as np
import pytest

from mash_cv.commands import stream as commands
from mash_cv.detection.mirror_scene import layout_matcher
from mash_cv.streaming.mirror_layout import (
    CENTERED, DEFAULT_LAYOUTS, PhonePicture, choose_layout, content_box, load_layouts,
)
from mash_cv.tools import mirror

from ..paths import CN_TEMPLATES, JP_TEMPLATES, SCREENSHOTS, SERVERS

FAKE = Path(__file__).with_name("fake_mirror_helper.py")
# iPhone 15/16 Pro logical size in landscape, at 2x.
PHONE = (1704, 786)


def read(name):
    image = cv2.imread(str(SCREENSHOTS / name))
    assert image is not None
    return cv2.resize(image, (1920, 1080), interpolation=cv2.INTER_AREA)


def layout_named(name):
    return next(layout for layout in load_layouts().layouts if layout.name == name)


def widen(canvas, layout, width=2340):
    """Draw a 16:9 screenshot the way a wide phone does, by undoing the mapping."""
    wide = np.full((1080, width, 3), 20, np.uint8)
    picture = PhonePicture(wide, load_layouts())
    x = picture.offset_x
    wide[:, x:x + 1920] = canvas
    for patch in layout.patches:
        dx, dy = picture.shift(patch)
        wide[patch.y0 + dy:patch.y1 + dy, x + dx + patch.x0:x + dx + patch.x1] = canvas[
            patch.y0:patch.y1, patch.x0:patch.x1]
    return wide


@pytest.fixture
def jp_session(cv_session):
    cv_session.store.load_templates(str(SERVERS / "shared/templates"), key_prefix="shared")
    cv_session.store.load_templates(JP_TEMPLATES, append=True)
    cv_session.settings.load_config(str(SERVERS / "shared/cv.json"))
    cv_session.settings.load_config(str(SERVERS / "jp/cv.json"), merge=True)
    return cv_session


@pytest.fixture
def helper(tmp_path, monkeypatch):
    program = tmp_path / "helper"
    program.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" "$@"\n')
    program.chmod(0o755)
    log = tmp_path / "log"

    def prepare(image, mode="ok", **extra):
        path = tmp_path / "phone.png"
        cv2.imwrite(str(path), image)
        monkeypatch.setenv("FAKE_MIRROR", f"{mode}|{path}|{log}")
        return dict(helperPath=str(program), control=True, **extra)

    prepare.log = lambda: [json.loads(line) for line in log.read_text().splitlines()]
    return prepare


def test_real_wide_capture_pins_hud_to_the_same_place_as_16_9(cv_session):
    cv_session.store.load_templates(CN_TEMPLATES)
    frame = cv2.imread(str(SCREENSHOTS / "friend_point_summon/inventory_sell.jpg"))
    # This picture is from an Android phone, where the HUD spreads wider.
    picture = PhonePicture(frame, replace(load_layouts(), hud_width=2160))
    assert picture.edge == 120
    canvas = cv2.cvtColor(picture.compose(layout_named("menu")), cv2.COLOR_BGR2GRAY)
    # read_inventory expects these controls 165 px and 200 px from the HUD edges.
    for name, center in (("close", 165), ("sell", 1920 - 200)):
        template = cv_session.store.get_template("summon_friends_point/inventory_" + name)
        _, score, _, (x, _) = cv2.minMaxLoc(cv2.matchTemplate(canvas[:140], template, cv2.TM_CCOEFF_NORMED))
        assert score > 0.86
        assert abs(x + template.shape[1] / 2 - center) <= 30


@pytest.mark.parametrize(("name", "expected"), [
    ("battle/cards/jp_command.png", "attack"),
    ("battle/actions/jp_order_change_confirm.png", "battleDialog"),
    ("support/jp_select.png", "support"),
    ("quests/interlude/jp_battle_ready.jpg", "battle"),
])
@pytest.mark.parametrize("size", [None, PHONE])
def test_jp_screens_select_their_layout_and_restore_the_canvas(jp_session, name, expected, size):
    canvas = read(name)
    wide = widen(canvas, layout_named(expected))
    if size:
        wide = cv2.resize(wide, size, interpolation=cv2.INTER_AREA)
    picture = PhonePicture(wide, load_layouts())
    layout, restored = choose_layout(picture, load_layouts(), layout_matcher(jp_session.settings, jp_session.store))
    assert layout.name == expected
    assert restored.shape == (1080, 1920, 3)
    # Patches that move up overlap their neighbours, so a few rows cannot be restored.
    assert cv2.absdiff(restored, canvas).mean() < (8 if size else 2)  # Resampling and overlaps only.


def test_unknown_and_16_9_pictures_stay_centered():
    config = load_layouts()
    wide = PhonePicture(np.zeros((1080, 2340, 3), np.uint8), config)
    assert choose_layout(wide, config, lambda *_: 0.0)[0] is CENTERED

    def unexpected(*_):
        raise AssertionError("16:9 needs no matching")

    flat = PhonePicture(np.zeros((720, 1280, 3), np.uint8), config)
    assert choose_layout(flat, config, unexpected)[0] is CENTERED


def test_taps_land_on_the_control_drawn_by_the_phone():
    layout = layout_named("attack")
    marks = {"back": (1801, 1022), "speed": (1693, 81), "card": (186, 732)}
    canvas = np.zeros((1080, 1920, 3), np.uint8)
    for x, y in marks.values():
        cv2.circle(canvas, (x, y), 9, (255, 255, 255), -1)
    phone = cv2.resize(widen(canvas, layout), PHONE, interpolation=cv2.INTER_AREA)
    picture = PhonePicture(phone, load_layouts())
    for point in marks.values():
        [(x, y)] = picture.to_window([point], layout)
        assert phone[int(y * PHONE[1]), int(x * PHONE[0])].min() > 200, point


def test_swipe_keeps_its_shape_across_patch_boundaries():
    picture = PhonePicture(np.zeros((1080, 2340, 3), np.uint8), load_layouts())
    points = picture.to_window([(100, 100), (1000, 100), (1800, 100)], layout_named("attack"))
    steps = np.diff([x * 2340 for x, _ in points])
    assert steps == pytest.approx([900, 800])


@pytest.mark.parametrize("scale", [1, 2])
def test_visible_toolbar_does_not_move_the_phone_screen(scale):
    hidden = np.zeros((355 * scale, 688 * scale, 4), np.uint8)
    hidden[37 * scale:347 * scale, 8 * scale:680 * scale] = 255  # Includes a thin outline at the top.
    shown = np.full_like(hidden, 255)
    shown[:4, :4] = shown[:4, -4:] = 0
    shown[0, :, 3] = np.minimum(shown[0, :, 3], 240)
    expected = (8 * scale, 38 * scale, 680 * scale, 347 * scale)
    assert content_box(hidden, (0, 0, 0, 0), scale) == expected
    assert content_box(shown, (0, 0, 0, 0), scale) == expected


def test_hud_edge_matches_the_measured_iphone_home_screen():
    # 874x402 pt phone. Measured shifts from 16:9: support filters -47 px, menu and attack buttons +49 px.
    picture = PhonePicture(np.zeros((618, 1344, 3), np.uint8), load_layouts())
    assert picture.edge == pytest.approx(48, abs=1)


def test_bottom_controls_are_read_and_tapped_above_the_home_indicator():
    picture = PhonePicture(np.zeros((1080, 2340, 3), np.uint8), load_layouts())
    picture.image[840 - 33, 210 - 115 + 111] = 255  # Skill 1 of servant 1 on the phone.
    canvas = picture.compose(layout_named("battle"))
    assert canvas[839, 111].min() == 255
    [(x, y)] = picture.to_window([(111, 839)], layout_named("battle"))
    assert (x * 2340, y * 1080) == pytest.approx((206.5, 807.5), abs=1)
    [(_, y)] = picture.to_window([(1801, 1022)], layout_named("attack"))
    assert y * 1080 == pytest.approx(1022.5 - 43)


def test_window_frame_is_trimmed_and_portrait_is_refused(tmp_path):
    frame = np.zeros((420, 880, 4), np.uint8)
    frame[10:410, 20:860] = 255
    assert content_box(frame, (0, 0, 0, 0)) == (20, 10, 860, 410)
    assert content_box(frame, (0.1, 0, 0, 0))[0] == 20 + 88
    with pytest.raises(ValueError, match="竖屏"):
        PhonePicture(np.zeros((800, 400, 4), np.uint8), load_layouts())
    raw = json.loads(DEFAULT_LAYOUTS.read_text())
    raw["layouts"][1]["patches"][0]["anchor"] = "top"
    broken = tmp_path / "layouts.json"
    broken.write_text(json.dumps(raw))
    with pytest.raises(ValueError, match="区域无效"):
        load_layouts(broken)


def test_stream_reads_recognizable_frames_and_sends_mapped_gestures(jp_session, helper):
    phone = cv2.resize(widen(read("battle/cards/jp_command.png"), layout_named("attack")), PHONE,
                       interpolation=cv2.INTER_AREA)
    started = commands.start_mirror_stream(jp_session, helper(phone))
    try:
        assert started["ok"], started
        assert (started["width"], started["height"]) == (1920, 1080)
        assert started["control"]["source"] == "iphoneMirroring"
        from mash_cv.commands.detection import detect
        assert detect(jp_session, {})["screen"] == "Attack"
        before = jp_session.frames.stream.get_latest_snapshot()[1]
        assert before["layout"] == "attack"
        touch = dict(streamId=started["control"]["streamId"], width=1920, height=1080, events=[
            dict(action=0, x=1801, y=1022, atMs=0), dict(action=1, x=1801, y=1022, atMs=40)])
        assert commands.send_touch(jp_session, touch) == {"ok": True}
        assert not commands.send_touch(jp_session, dict(touch, streamId="old"))["ok"]
        assert jp_session.frames.stream.get_latest_snapshot()[1]["frameId"] > before["frameId"]
    finally:
        commands.stop_stream(jp_session, {})
    argv, gesture = helper.log()
    assert argv["argv"] == ["serve", "--control"]
    # 1801 on the canvas, 210 px for the centered crop, 48 px for the right HUD edge.
    assert gesture["events"][0]["x"] == pytest.approx((1801.5 + 210 + 48) / 2340, abs=1e-3)
    assert [event["atMs"] for event in gesture["events"]] == [0, 40]


def test_covered_window_reports_the_failed_tap_and_keeps_the_stream(jp_session, helper):
    started = commands.start_mirror_stream(jp_session, helper(np.zeros((786, 1704, 3), np.uint8), "covered"))
    try:
        touch = dict(streamId=started["control"]["streamId"], width=1920, height=1080, events=[
            dict(action=0, x=5, y=5, atMs=0), dict(action=1, x=5, y=5, atMs=0)])
        assert "遮挡" in commands.send_touch(jp_session, touch)["error"]
        assert jp_session.frames.stream.is_alive()
    finally:
        commands.stop_stream(jp_session, {})


def test_ended_mirroring_keeps_the_last_game_picture_for_a_moment(jp_session, helper, monkeypatch):
    now = [100.0]
    commands.start_mirror_stream(jp_session, helper(read("battle/cards/jp_command.png")))
    stream = jp_session.frames.stream
    monkeypatch.setattr("mash_cv.streaming.mirror.time.monotonic", lambda: now[0])
    game = stream.get_latest_bgr()
    stream._on_frame(np.zeros((1436, 650, 4), np.uint8))

    def later(seconds):
        now[0] += seconds
        stream._last_contact = now[0]
        return stream.get_latest_bgr()

    assert np.array_equal(later(0.5), game)
    # A paused run does not read. The time away must not end the stream.
    assert np.array_equal(later(600), game)
    for _ in range(5):
        assert later(0.9) is not None
    assert later(0.9) is None
    assert "竖屏" in stream.stopped_error


def test_helper_failures_keep_their_reason(jp_session, helper):
    wide = np.zeros((786, 1704, 3), np.uint8)
    assert "屏幕录制" in commands.start_mirror_stream(jp_session, helper(wide, "denied"))["error"]
    assert "竖屏" in commands.start_mirror_stream(jp_session, helper(np.zeros((900, 420, 3), np.uint8)))["error"]
    assert "助手" in commands.mirror_snapshot(jp_session, {})["error"]
    assert commands.start_mirror_stream(jp_session, helper(wide, "vanish"))["ok"]
    stream = jp_session.frames.stream
    assert stream.wait_for_new_snapshot(10_000, timeout=3) == (None, None)
    assert "找不到 iPhone 镜像窗口" in stream.stopped_error
    commands.stop_stream(jp_session, {})


def test_snapshot_returns_a_png_without_control(jp_session, helper):
    result = commands.mirror_snapshot(jp_session, helper(np.zeros((786, 1704, 3), np.uint8)))
    assert result["ok"] and result["pngB64"].startswith("iVBOR")
    assert helper.log()[0]["argv"] == ["serve"]


def test_calibration_reports_where_the_phone_draws_a_control(jp_session, helper, tmp_path, capsys):
    phone = widen(read("battle/cards/jp_command.png"), layout_named("attack"))
    mirror.main(["capture", "--helper", helper(phone)["helperPath"], "--out", str(tmp_path / "raw")])
    [image] = (tmp_path / "raw").glob("*.png")
    capsys.readouterr()
    mirror.main(["analyze", str(image), "--servers", str(SERVERS), "--out", str(tmp_path / "mapped")])
    report = json.loads(capsys.readouterr().out)
    assert report["layout"] == "attack"
    speed = next(item for item in report["controls"] if "battle_speed" in item["template"])
    assert speed["dx"] == pytest.approx(48 + 93, abs=25)
    assert [path.name.endswith("-attack.png") for path in (tmp_path / "mapped").iterdir()] == [True]


def test_calibration_tap_passes_window_fractions(helper, tmp_path, capsys):
    command = helper(np.zeros((786, 1704, 3), np.uint8))
    mirror.main(["tap", "--helper", command["helperPath"], "--at", "0.25", "0.5", "--to", "0.75", "0.5",
                 "--wait", "0", "--out", str(tmp_path / "tap")])
    assert json.loads(capsys.readouterr().out)["tapChange"] == 0
    argv, gesture = helper.log()
    assert argv["argv"] == ["serve", "--control"]
    events = gesture["events"]
    assert [events[0]["action"], events[1]["action"], events[-1]["action"]] == [0, 2, 1]
    assert (events[0]["x"], events[-1]["x"]) == (0.25, 0.75)
