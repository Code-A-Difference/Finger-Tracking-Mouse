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
                             last_gaze_features=None)

    class Main(QWidget):
        pass

    main = Main()
    main.engine = engine
    main.settings = ft.Settings()
    main.output = SimpleNamespace(backend=SimpleNamespace(desktop_rect=lambda screen: (0, 0, 800, 600)))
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
