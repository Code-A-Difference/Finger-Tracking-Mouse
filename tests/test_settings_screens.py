"""The Settings and Help pages, the corner camera, and the options for seeing
and hearing. Offscreen, with no camera."""

import os
import sys
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("cv2")


@pytest.fixture
def window(tmp_path, monkeypatch):
    for var in ("APPDATA", "XDG_CONFIG_HOME", "HOME", "USERPROFILE"):
        monkeypatch.setenv(var, str(tmp_path))
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    import Finger_tracker as ft
    import ui_theme

    monkeypatch.setattr(ft, "list_cameras", lambda: [])
    monkeypatch.setattr(ft, "probe_camera_indices", lambda: [])
    app = QApplication.instance() or QApplication([])
    w = ft.MainWindow(tmp_path / "logs")
    w.show()
    app.processEvents()
    yield SimpleNamespace(app=app, ft=ft, w=w, panel=w.settings_panel, theme=ui_theme)
    w.tick.stop()
    w.mini.hide()
    w.hide()
    w.watchdog.stop()
    ui_theme.set_look("normal", False)


def shown(x, key="settings"):
    """The rows' names on a page that can be seen by scrolling."""
    page = x.w.stack.widget([x.w.stack.widget(i).property("page_key") for i in range(x.w.stack.count())].index(key))
    from PySide6.QtWidgets import QLabel
    return [l.text() for l in page.widget().findChildren(QLabel)
            if l.objectName() == "rowTitle" and l.isVisibleTo(page.widget())]


@pytest.mark.parametrize("mode, mine, others", [
    ("head", "Click with", ("How to pinch", "Typing speed", "Click by")),
    ("sign", "Typing speed", ("How to pinch", "Click with", "Click by")),
    ("hand", "How to pinch", ("Click with", "Typing speed", "Click by")),
    ("eye", "Click by", ("How to pinch", "Typing speed", "Click with")),
])
def test_settings_only_show_the_way_of_steering_in_use(window, mode, mine, others):
    window.w.change_settings(tracking_mode=mode)
    rows = shown(window)
    assert mine in rows and not set(others) & set(rows)
    assert len(rows) <= 14, rows


def test_more_options_opens_and_closes(window):
    assert "Screen" not in shown(window)
    window.panel.more_button.click()
    assert "Screen" in shown(window)
    window.panel.more_button.click()
    assert "Screen" not in shown(window)


def test_every_setting_the_old_window_had_is_still_there(window):
    assert {"head_pointer_mode", "head_click", "head_mouth_action", "head_smile_action", "head_swap_winks", "snap_enabled",
            "sign_capitals", "click_enabled", "drag_enabled", "scroll_enabled", "scroll_reverse", "eye_click_mode",
            "screen", "show_halo", "show_mini_window", "pause_on_physical_mouse", "mirror", "hide_gesture_enabled",
            "show_diagnostics", "verbose_logging", "check_for_updates"} <= set(window.panel.controls)
    import app_settings
    assert {name for name, _ in window.panel.presets} == set(app_settings.PRESETS)


def test_one_press_picks_and_saves_a_choice(window):
    window.w.change_settings(tracking_mode="head")
    speed = dict(window.panel.presets)["head_speed"]
    speed.buttons[2].click()
    assert window.w.settings.head_speed == 65 and speed.value() == 2
    speed.buttons[2].click()                       # pressing it again doesn't unpick it
    assert speed.value() == 2


def test_numbers_from_an_older_version_are_kept_and_said(window):
    window.w.change_settings(tracking_mode="head", head_speed=51)
    window.panel.load(window.w.settings)
    speed = dict(window.panel.presets)["head_speed"]
    assert speed.value() is None and window.w.settings.head_speed == 51
    assert "earlier version" in speed.row.hint_label.text()


def test_scrolling_past_a_dropdown_leaves_it_alone(window):
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent

    combo = window.w.camera_combo
    window.w._cameras_found([])                     # fills in "Automatic"
    combo.addItem("Another camera", "cv:1")
    combo.setFocus()
    before = combo.currentIndex()
    event = QWheelEvent(QPointF(5, 5), QPointF(5, 5), QPoint(), QPoint(0, -120), Qt.MouseButton.NoButton,
                        Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
    window.app.sendEvent(combo, event)
    assert combo.currentIndex() == before and window.w.settings.camera == "auto"


@pytest.mark.parametrize("text_size", ["normal", "large", "largest"])
@pytest.mark.parametrize("width", [900, 1280])
def test_targets_are_big_enough_and_nothing_is_cut_off(window, text_size, width):
    from PySide6.QtGui import QFontDatabase
    from PySide6.QtWidgets import QAbstractButton, QComboBox, QLineEdit

    # offscreen has no fonts of its own, and its stand-in is far wider than any real one
    font = next((f for f in ("C:/Windows/Fonts/segoeui.ttf", "/System/Library/Fonts/SFNS.ttf",
                             "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf") if os.path.exists(f)), None)
    if font is None or QFontDatabase.addApplicationFont(font) < 0:
        pytest.skip("no real font to measure with")
    family = QFontDatabase.applicationFontFamilies(QFontDatabase.addApplicationFont(font))[0]
    f = window.app.font()
    f.setFamily(family)
    window.app.setFont(f)
    window.w._apply_style()
    window.w.change_settings(text_size=text_size)
    window.w.resize(width, 700)
    window.panel.show_more(True)
    for mode in ("head", "sign", "hand", "eye"):
        window.w.change_settings(tracking_mode=mode)
        for key in ("setup", "settings", "help"):
            window.w.open_page(key)
            for _ in range(6):
                window.app.processEvents()
            area = window.w.stack.currentWidget()
            assert area.widget().width() <= area.viewport().width(), (mode, key)
            for c in area.widget().findChildren(QAbstractButton) + area.widget().findChildren(QComboBox) \
                    + area.widget().findChildren(QLineEdit):
                if not c.isVisibleTo(area.widget()) or type(c).__name__ == "QRadioButton":
                    continue                       # a radio button's target is its whole tile
                assert c.height() >= 44, (mode, key, c.accessibleName() or c.text())
                assert c.width() >= min(c.sizeHint().width(), c.minimumSizeHint().width()), (mode, key, c.accessibleName())


def contrast(a, b):
    def lum(h):
        v = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        v = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in v]
        return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2]
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


@pytest.mark.parametrize("palette, least", [("LIGHT", 4.5), ("DARK", 4.5), ("LIGHT_CONTRAST", 7), ("DARK_CONTRAST", 7)])
def test_words_stand_out(window, palette, least):
    c = getattr(window.theme, palette)
    pairs = [(t, g) for t in ("text", "text2") for g in ("ground", "surface", "surface2", "select")]
    pairs += [("on_accent", "accent"), ("on_accent", "accent_hover"), ("preview_text", "preview")]
    pairs += [(s, g) for s in ("ok", "warn", "bad", "idle") for g in (s + "_bg", "surface")]
    assert {p: round(contrast(c[p[0]], c[p[1]]), 2) for p in pairs if contrast(c[p[0]], c[p[1]]) < least} == {}


def test_corner_camera_goes_where_it_is_told_and_dragged(window):
    from PySide6.QtCore import QPoint

    mini, area = window.w.mini, window.app.primaryScreen().availableGeometry()
    for corner in ("top_left", "top_right", "bottom_left", "bottom_right"):
        window.w.change_settings(mini_corner=corner)
        assert area.contains(mini.geometry())
        assert (mini.geometry().center().y() > area.center().y()) == corner.startswith("bottom")
        assert (mini.geometry().center().x() > area.center().x()) == corner.endswith("right")
    mini._grab = QPoint(0, 0)                      # dropped near the top left
    mini.move(area.left() + 60, area.top() + 40)
    mini.mouseReleaseEvent(None)
    assert window.w.settings.mini_corner == "top_left"
    assert window.panel.controls["mini_corner"].value() == "top_left"
    small = mini.width()
    window.w.change_settings(mini_size="large")
    assert mini.width() > small


def test_sounds_for_losing_and_finding_the_person(window, monkeypatch):
    played = []
    monkeypatch.setattr(window.ft.sounds, "play", played.append)
    view = SimpleNamespace(camera_state="connected", tracked=False)
    window.w.change_settings(sounds=True)
    window.w._watch_for_person(view, 0.0)
    window.w._watch_for_person(view, 60.0)         # nobody there yet: nothing has been lost
    view.tracked = True
    window.w._watch_for_person(view, 61.0)
    view.tracked = False
    window.w._watch_for_person(view, 62.0)
    assert played == []
    window.w._watch_for_person(view, 64.0)
    window.w._watch_for_person(view, 70.0)
    view.tracked = True
    window.w._watch_for_person(view, 71.0)
    window.w._on_output_event("clicked", "")
    assert played == ["lost", "found", "click"]
    window.w.change_settings(sounds=False)
    window.w._on_output_event("clicked", "")
    assert len(played) == 3


def test_sound_files_are_real_audio(tmp_path):
    import wave

    import sounds
    for name in sounds.TONES:
        with wave.open(str(sounds.wav_file(name, tmp_path))) as f:
            assert f.getnframes() > 500


def test_starting_with_the_computer_waits_for_a_camera(window, monkeypatch):
    starts = []
    monkeypatch.setattr(window.w, "start_tracking", lambda: starts.append(1))
    monkeypatch.setattr(window.ft.QTimer, "singleShot", lambda *a: None)
    window.w.start_by_itself()
    window.w._cameras_found([])
    assert starts == []
    window.w._cameras_found([window.ft.CameraInfo("cv:0", "Webcam")])
    assert starts == [1]
    window.w._cameras_found([window.ft.CameraInfo("cv:0", "Webcam")])     # a later refresh doesn't start it again
    assert starts == [1]


def test_start_at_login_that_is_refused_stays_off(window, monkeypatch):
    def refuse():
        raise OSError("no")
    monkeypatch.setattr(window.ft.start_at_login, "enable", refuse)
    monkeypatch.setattr(window.ft.QMessageBox, "warning", lambda *a: None)
    window.panel.login_switch.setChecked(True)
    assert not window.w.settings.start_at_login and not window.panel.login_switch.isChecked()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows registry")
def test_start_at_login_registers_and_unregisters(monkeypatch):
    import winreg

    import start_at_login
    key = r"Software\FingerMouseTest"
    monkeypatch.setattr(start_at_login, "RUN_KEY", key)      # never the real start-up list
    try:
        start_at_login.enable()
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
            value = winreg.QueryValueEx(k, "Finger Mouse")[0]
        assert value.endswith("--start") and "Finger_tracker.py" in value
        start_at_login.disable()
        start_at_login.disable()                             # twice is fine
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k, pytest.raises(FileNotFoundError):
            winreg.QueryValueEx(k, "Finger Mouse")
    finally:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
