"""The position screen and eye calibration move on by themselves: the person
using them usually can't press a key. Offscreen, with a stand-in engine."""

import time
from types import SimpleNamespace

import numpy as np
import pytest

pytest.importorskip("PySide6")
pytest.importorskip("cv2")

from body_position import FacePose  # noqa: E402

GOOD = FacePose(0.0, -0.2, 0.16)


def pump(app, seconds, until):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        if until():
            return True
        time.sleep(0.01)
    return until()


@pytest.fixture
def setup(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QWidget

    import Finger_tracker as ft

    app = QApplication.instance() or QApplication([])
    engine = SimpleNamespace(face_pose=GOOD, view=SimpleNamespace(preview=np.zeros((360, 640, 3), np.uint8)),
                             last_gaze_features=None, last_gaze_head=(0.0, 0.0), last_gaze_blink=0.0, gaze_seq=0)

    class Main(QWidget):
        pass

    main = Main()
    main.engine = engine
    main.settings = ft.Settings()
    g, dpr = app.primaryScreen().geometry(), app.primaryScreen().devicePixelRatio()
    native = (g.x(), g.y(), round(g.width() * dpr), round(g.height() * dpr))      # what the pointer works in
    main.output = SimpleNamespace(backend=SimpleNamespace(desktop_rect=lambda screen: native))
    return app, ft, main


def test_position_screen_continues_once_they_hold_still(setup, monkeypatch):
    app, ft, main = setup
    monkeypatch.setattr(ft.PositionDialog, "HOLD_SECONDS", 0.2)
    dialog = ft.PositionDialog(main)
    dialog.show()
    assert pump(app, 3, lambda: dialog.result() == ft.QDialog.DialogCode.Accepted)


def test_position_screen_waits_and_says_what_to_do_when_too_close(setup, monkeypatch):
    app, ft, main = setup
    monkeypatch.setattr(ft.PositionDialog, "HOLD_SECONDS", 0.2)
    main.engine.face_pose = FacePose(0.0, -0.2, 0.4)
    dialog = ft.PositionDialog(main)
    dialog.show()
    assert not pump(app, 0.5, lambda: not dialog.isVisible())
    assert dialog.advice.text() == "Move back a little" and dialog.bar.value() == 0
    dialog.reject()


def test_calibration_starts_without_a_key_press(setup, monkeypatch):
    app, ft, main = setup
    monkeypatch.setattr(ft.CalibrationDialog, "COUNTDOWN", 1)
    dialog = ft.CalibrationDialog(main)
    assert dialog.plan == [("fix", ft.CalibrationDialog.QUICK)]     # the short one is the default
    dialog.show()
    assert "Starting in 1" in dialog.hint.text()
    assert pump(app, 3, lambda: "Dot 1 of 13" in dialog.hint.text())
    dialog.reject()


def test_cancelling_during_the_countdown_never_starts(setup, monkeypatch):
    app, ft, main = setup
    monkeypatch.setattr(ft.CalibrationDialog, "COUNTDOWN", 1)
    dialog = ft.CalibrationDialog(main)
    dialog.show()
    dialog.reject()
    assert not pump(app, 1.5, lambda: dialog._started)


def eyes_looking_at(x, y, noise, rng):
    """Made-up but lifelike eye measurements for somebody looking at (x, y) of the screen."""
    from gesture_state import gaze_features

    gx = (x - 0.5) * 0.5 + 0.05 * (x - 0.5) * (y - 0.5) + rng.gauss(0, noise)
    gy = (y - 0.5) * 0.25 + rng.gauss(0, noise)
    openness = 0.34 - 0.1 * y + rng.gauss(0, noise)
    head = (rng.gauss(0, 0.01), 0.6 + rng.gauss(0, 0.01))
    return gaze_features((gx, gy), head, ((gx + 0.02, gy), (gx - 0.02, gy)), openness)


@pytest.mark.parametrize("thorough", [False, True])
def test_calibration_finishes_and_lands_where_they_look(setup, monkeypatch, thorough):
    """The whole screen, start to saved result. The quick one once refused every calibration."""
    import random

    app, ft, main = setup
    rng = random.Random(4)
    D = ft.CalibrationDialog
    for name, value in (("COUNTDOWN", 1), ("SETTLE_MS", 20), ("SAMPLE_MS", 260), ("PURSUIT_MS", 2500)):
        monkeypatch.setattr(D, name, value)
    saved = {}
    main.change_settings = saved.update
    problems = []
    monkeypatch.setattr(ft.QMessageBox, "warning", lambda *a: problems.append(a[2]))
    dialog = D(main, thorough=thorough)
    look = ft.QTimer(dialog, interval=8)

    def person():
        spot = dialog.target.geometry().center()
        main.engine.last_gaze_features = eyes_looking_at(spot.x() / dialog.width(), spot.y() / dialog.height(), 0.003, rng)
        main.engine.gaze_seq += 1

    look.timeout.connect(person)
    look.start()
    dialog.show()
    dialog._begin()
    pump(app, 40, lambda: not dialog.isVisible())
    assert not problems and dialog.result() == ft.QDialog.DialogCode.Accepted
    cal = ft.GazeCalibration.from_json(saved["eye_calibration"])
    assert cal.is_calibrated and saved["eye_reference"]
    misses = []
    for x in (0.1, 0.35, 0.6, 0.9):
        for y in (0.1, 0.4, 0.65, 0.9):
            px, py = cal.apply(eyes_looking_at(x, y, 0.0, random.Random(1)))
            misses.append(((px - x) ** 2 + (py - y) ** 2) ** 0.5)
    assert sum(misses) / len(misses) < 0.05, misses


def test_every_dot_is_on_the_screen_where_the_pointer_would_go(setup):
    app, ft, main = setup
    dialog = ft.CalibrationDialog(main)
    for fx, fy in dialog.QUICK + dialog.GRID:
        dialog._move_target(fx, fy)
        spot = dialog.target.geometry().center()
        assert abs(spot.x() - fx * dialog.width()) <= 3 and abs(spot.y() - fy * dialog.height()) <= 3
    dialog.reject()


def test_recentring_with_nobody_in_view_changes_nothing(setup, monkeypatch):
    app, ft, main = setup
    monkeypatch.setattr(ft.CalibrationDialog, "SETTLE_MS", 10)
    monkeypatch.setattr(ft.CalibrationDialog, "SAMPLE_MS", 50)
    main.change_settings = lambda **k: pytest.fail("saved a calibration with nobody there")
    monkeypatch.setattr(ft.QMessageBox, "warning", lambda *a: None)
    dialog = ft.CalibrationDialog(main, recentre=True)
    dialog.show()
    assert pump(app, 3, lambda: not dialog.isVisible())
    assert dialog.result() == ft.QDialog.DialogCode.Rejected


def test_opening_it_twice_shows_the_first_one(setup, tmp_path):
    _app, ft, _main = setup
    first = ft.only_copy(tmp_path)
    assert first is not None and ft.only_copy(tmp_path) is None
    assert (tmp_path / ft.SHOW_REQUEST).exists()
    first.unlock()
    assert ft.only_copy(tmp_path) is not None and not (tmp_path / ft.SHOW_REQUEST).exists()
