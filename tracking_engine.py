"""The tracking loop: newest camera frame -> hand landmarks -> gestures ->
pointer commands. No Qt here, so it runs (and is tested) without a window.

Threads and who owns what:

    camera thread    FrameGrabber      reads the webcam, keeps the newest frame
    tracking thread  TrackingEngine    this file: inference and gestures
    output thread    PointerOutput     moves and clicks the real pointer
    UI thread        Qt                reads ``engine.view`` on a timer

The engine never waits on the UI or the pointer, and nothing waits on the
engine: the window polls a snapshot, the pointer thread takes commands from
a queue. If the camera stalls, the engine sees no new frame, lets go of the
mouse and restarts the grabber; if inference throws, it rebuilds the hand
tracker; a result that arrives too late to trust is treated as "no hand".
"""

from __future__ import annotations

import logging
import math
import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import cv2
import numpy as np

import body_position
import eye_pose
import hand_pose
import head_pose
import sign_language
from app_settings import load_signs_text
from app_settings import Settings
from camera import CameraCapabilities, CameraInfo, FrameGrabber, make_source
from eye_tracker import EyeTracker, draw_eye_points
from gesture_state import DwellClick, FaceSwitch, SnapLock, GazeCalibration, gaze_features, HeadPointer, HeldPose, PinchGesture, \
    PointerFilter, PointerStabilizer, ScrollGesture, WinkClick
from hand_tracker import HandTracker, draw_landmarks
from pointer_output import PointerOutput

log = logging.getLogger(__name__)

INFERENCE_WIDTH = 640          # frames are shrunk to this before hand/face tracking
STALE_AFTER = 0.5              # s: a result about an older frame is not acted on
CAMERA_STALL_AFTER = 2.5       # s without a frame before the camera is restarted
PREVIEW_FPS = 15

CAMERA_KEYS = ("camera", "camera_resolution", "stream_url")
TRACKER_FACTORIES: dict[str, Callable[[], Any]] = {"hand": HandTracker, "eye": EyeTracker, "head": EyeTracker,
                                                   "sign": HandTracker}
FACE_MODES = ("eye", "head")   # modes that run the face model


@dataclass
class View:
    """What the window shows. Replaced wholesale, so reading it is always consistent."""
    preview: Optional[np.ndarray] = None      # RGB
    preview_seq: int = 0
    cursor: Optional[tuple[int, int]] = None  # native desktop coordinates
    gesture: str = "starting"
    label: str = "Starting…"
    tracked: bool = False          # a hand (hand mode) or a face (eye mode) is in view
    camera_state: str = "opening"
    camera_detail: Any = None
    position_hint: str = ""        # e.g. "Move back a little"; "" = sitting well
    diagnostics: dict[str, Any] = field(default_factory=dict)


class TrackingEngine(threading.Thread):
    """Runs until ``stop()``. Posts ``(kind, payload)`` events to ``events``."""

    def __init__(self, settings: Settings, output: PointerOutput, cameras: list[CameraInfo],
                 tracker_factory: Optional[Callable[[], Any]] = None,
                 grabber_factory: Callable[..., FrameGrabber] = FrameGrabber,
                 clock: Callable[[], float] = time.monotonic) -> None:
        super().__init__(name="tracking", daemon=True)
        self.settings = settings
        self.output = output
        self.cameras = cameras
        # None (the production default) means "pick hand vs. eye from settings";
        # tests pass their own fake tracker, which then applies to either mode.
        self._tracker_factory_override = tracker_factory
        self.grabber_factory = grabber_factory
        self.clock = clock
        self.events: "queue.Queue[tuple[str, Any]]" = queue.Queue()
        self.view = View()
        self.preview_width = 640

        self._halt = threading.Event()
        self._pending_settings: Optional[Settings] = None
        self._settings_lock = threading.Lock()
        self.grabber: Optional[FrameGrabber] = None
        self.tracker: Any = None
        self._last_seq = 0

        s = settings
        self.pinch = PinchGesture(s.pinch_threshold / 100, s.pinch_hold_ms / 1000, s.click_stability,
                                  s.release_threshold / 100, s.drag_enabled)
        self.filter = PointerFilter(s.smoothing)
        self.stabilizer = PointerStabilizer()
        self.scroll = ScrollGesture(s.scroll_sensitivity, s.scroll_dead_zone / 100, s.scroll_reverse)
        self.hide = HeldPose(s.hide_gesture_hold_ms / 1000)

        # eye tracking
        self.gaze_filter = PointerFilter(s.eye_smoothing)
        self.gaze_calibration = GazeCalibration.from_json(s.eye_calibration)
        self.dwell = DwellClick(s.eye_dwell_ms / 1000, s.eye_dwell_radius / 100)
        self.last_gaze_offset: Optional[tuple[float, float]] = None   # read by the calibration dialog
        self.last_gaze_head: tuple[float, float] = (0.0, 0.0)
        self.last_gaze_blink: float = 0.0
        self.last_gaze_features: Optional[tuple[float, ...]] = None   # None = no eyes in view right now
        self.gaze_seq = 0                # bumps with every new reading, so none is counted twice
        self.calibrating = False         # a set-up screen is open: keep measuring, leave the pointer alone
        self._open_points: list[tuple[float, tuple[int, int]]] = []   # where they looked, just before now
        self._blink_since: Optional[float] = None
        self._blink_fired = False

        # where the person is (eye and head modes); read by the set-up screens
        self.face_pose: Optional[body_position.FacePose] = None
        self.reference_pose = body_position.from_text(s.eye_reference)
        self.screen_mm = body_position.DEFAULT_SCREEN_MM            # set by the window
        self._off_since: Optional[float] = None
        self._position_hint = ""

        # head pointer
        self.head = HeadPointer(s.head_pointer_mode, s.head_speed, s.head_acceleration, s.head_dead_zone,
                                s.head_smoothing, s.head_reach)
        self.wink = WinkClick(s.head_wink_ms / 1000)
        self.mouth = FaceSwitch(on=0.38, off=0.2, hold_seconds=0.12)
        self.smile = FaceSwitch(on=0.65, off=0.35, hold_seconds=0.35)
        self._head_pos: Optional[tuple[float, float]] = None
        self._head_paused = False
        self._head_dragging = False
        self._head_scroll_ref: Optional[float] = None
        self._head_recentre = False
        self.snap = SnapLock(s.snap_strength / 100)

        # sign-language typing
        self.sign_book = sign_language.SignBook.from_json(load_signs_text())
        self.sign_typer = sign_language.SignTyper(s.sign_hold_ms / 1000, s.sign_confidence / 100)
        self.last_sign_features: Optional[tuple[float, ...]] = None   # read by the teaching dialog
        self.sign_frame_seq = 0                                        # bumps every frame a hand was seen
        self.sign_seen: tuple[Optional[str], float] = (None, 0.0)     # what it currently recognises
        self.teaching = False            # the teaching dialog is open: recognise, but never type
        self._reload_signs = False

        # diagnostics
        self.infer_started: Optional[float] = None
        self.loop_started: Optional[float] = None
        self.infer_ms = 0.0
        self.loop_fps = 0.0
        self.inference_errors = 0
        self.frames_processed = 0
        self.stale_frames = 0
        self._last_preview = 0.0
        self._preview_seq = 0
        self._desktop: tuple[int, int, int, int] = (0, 0, 1920, 1080)
        self._desktop_checked = -1e9
        self._last_cursor: Optional[tuple[int, int]] = None
        self._hand_frames = 0
        self._face_frames = 0
        self._label = "Starting…"
        self._gesture = "starting"
        self._camera_state = "opening"
        self._camera_detail: Any = None
        self._frame_times: list[float] = []

    # -- control, from any thread -------------------------------------------
    def stop(self) -> None:
        self._halt.set()

    def update_settings(self, settings: Settings) -> None:
        with self._settings_lock:
            self._pending_settings = settings

    def camera_command(self, command: str, value: Any = None) -> None:
        if self.grabber is not None:
            self.grabber.request(command, value)

    def post(self, kind: str, payload: Any = None) -> None:
        self.events.put((kind, payload))

    # -- the loop -------------------------------------------------------------
    def run(self) -> None:
        try:
            self._run()
        except Exception as exc:  # the loop must never die holding the mouse
            log.exception("Tracking stopped by an unexpected error")
            self.post("fatal", f"Tracking stopped: {exc}")
        finally:
            self._release_everything()
            if self.grabber is not None:
                self.grabber.stop()
            if self.tracker is not None:
                self.tracker.close()
            self.post("stopped", None)

    def _run(self) -> None:
        self._start_grabber()
        if not self._make_tracker():
            return
        errors_in_row = 0
        while not self._halt.is_set():
            self._apply_pending_settings()
            frame = self.grabber.wait_frame(self._last_seq, 0.2) if self.grabber else None
            now = self.clock()
            if frame is None:
                self._no_frame(now)
                continue
            self._last_seq = frame.seq
            self.loop_started = now
            try:
                self._process(frame.image, frame.captured_at)
                errors_in_row = 0
            except Exception:
                errors_in_row += 1
                log.exception("Frame processing failed")
                self._release_everything()
                if errors_in_row >= 30:
                    raise
            finally:
                self.loop_started = None

    def _tracker_factory(self) -> Callable[[], Any]:
        return self._tracker_factory_override or TRACKER_FACTORIES[self.settings.tracking_mode]

    def _make_tracker(self) -> bool:
        try:
            self.tracker = self._tracker_factory()()
            return True
        except Exception as exc:
            log.exception("Tracker failed to start")
            self.post("fatal", str(exc))
            return False

    def _start_grabber(self) -> None:
        if self.grabber is not None:
            self.grabber.stop()   # a grabber stuck in a driver call is abandoned, not waited on
        s = self.settings
        source = make_source(s.camera, s.camera_resolution, s.camera_zoom, s.stream_url, self.cameras)
        self._last_seq = 0        # every grabber counts its frames from the start
        self.grabber = self.grabber_factory(source, self._on_camera_status)
        self.grabber.start()

    def _on_camera_status(self, state: str, detail: Any) -> None:
        # Called from the camera thread.
        self._camera_state, self._camera_detail = state, detail
        if state == "connected" and isinstance(detail, CameraCapabilities):
            self._label = "Look at the camera" if self.settings.tracking_mode in FACE_MODES else "Show one hand to the camera"
        elif state == "error":
            self._label = str(detail)
        elif state == "reconnecting":
            self._label = str(detail)
        self.post("camera", (state, detail))
        self._publish()

    # -- settings -----------------------------------------------------------
    def _apply_pending_settings(self) -> None:
        with self._settings_lock:
            new, self._pending_settings = self._pending_settings, None
        if new is None:
            return
        old = self.settings
        self.settings = new
        self.pinch.configure(new.pinch_threshold / 100, new.release_threshold / 100,
                             new.pinch_hold_ms / 1000, new.click_stability, new.drag_enabled)
        self.filter.set_smoothing(new.smoothing)
        self.scroll.configure(new.scroll_sensitivity, new.scroll_dead_zone / 100, new.scroll_reverse)
        self.hide.hold_seconds = new.hide_gesture_hold_ms / 1000
        self.gaze_filter.set_smoothing(new.eye_smoothing)
        self.dwell.configure(new.eye_dwell_ms / 1000, new.eye_dwell_radius / 100)
        self.head.configure(new.head_pointer_mode, new.head_speed, new.head_acceleration, new.head_dead_zone,
                            new.head_smoothing, new.head_reach)
        self.wink.hold_seconds = new.head_wink_ms / 1000
        self.snap.configure(new.snap_strength / 100)
        self.sign_typer.hold_seconds = new.sign_hold_ms / 1000
        self.sign_typer.min_confidence = new.sign_confidence / 100
        if not new.snap_enabled:
            self.snap.reset()
        if new.head_pointer_mode != old.head_pointer_mode:
            self.head.reset()
            self.head.recentre()
        if new.eye_calibration != old.eye_calibration:
            self.gaze_calibration = GazeCalibration.from_json(new.eye_calibration)
        if new.eye_reference != old.eye_reference:
            self.reference_pose = body_position.from_text(new.eye_reference)
        self.output.pause_on_physical_mouse = new.pause_on_physical_mouse
        if not new.click_enabled and old.click_enabled:
            self._send(self.pinch.cancel())
        if new.head_mouth_action != old.head_mouth_action:
            self._drop_head_drag()         # the mouth means something else now: let go of what it held
            self.mouth.reset()
            self._head_scroll_ref = None
        if new.head_smile_action != "pause":
            self._head_paused = False      # nothing could un-pause it any more
        if new.screen != old.screen:
            self._desktop_checked = -1e9
        if new.tracking_mode != old.tracking_mode:
            # A different model entirely: let go of everything, close the old
            # tracker, open the new one, and reset filters tuned for the mode
            # that just left so the new mode doesn't inherit a stale gesture.
            self._release_everything()
            self.filter.reset()
            self.gaze_filter.reset()
            self.head.reset()
            self._head_pos = None
            self._head_paused = False
            self._label = "Switching tracking mode…"
            self._rebuild_tracker()
        if any(getattr(new, k) != getattr(old, k) for k in CAMERA_KEYS):
            # Switching cameras: let go of everything first, then switch.
            self._release_everything()
            self._label = "Switching camera…"
            self._start_grabber()
        elif new.camera_zoom != old.camera_zoom and new.camera_zoom >= 0:
            self.camera_command("zoom", new.camera_zoom)

    # -- per frame ----------------------------------------------------------
    def _no_frame(self, now: float) -> None:
        """No new frame within the wait: treat as no hand/face, and watch for a dead camera."""
        if self.settings.tracking_mode == "eye":
            self._eye_absent(now)
        elif self.settings.tracking_mode == "head":
            self._head_absent(now)
        elif self.settings.tracking_mode == "sign":
            self._sign_frame(None, now)
        else:
            self._hand_absent(now)
        g = self.grabber
        if g is None or self._halt.is_set():
            return
        age = g.latest_age()
        if g.connected and age is not None and age > CAMERA_STALL_AFTER:
            log.warning("No camera frame for %.1f s; restarting the camera", age)
            self._label = "The camera stopped responding. Reconnecting…"
            self.post("camera", ("reconnecting", self._label))
            self._start_grabber()
        elif not g.is_alive() and not g.stopped:
            self._start_grabber()
        self._publish()

    def _desktop_rect(self, now: float) -> tuple[int, int, int, int]:
        if now - self._desktop_checked > 2.0:   # screens can be plugged in at any time
            try:
                rect = self.output.backend.desktop_rect(self.settings.screen)
                if rect[2] > 0 and rect[3] > 0:
                    self._desktop = rect
            except Exception:
                log.exception("Couldn't read the desktop size")
            self._desktop_checked = now
        return self._desktop

    def _process(self, image: np.ndarray, captured_at: float) -> None:
        s = self.settings
        if s.mirror:
            image = cv2.flip(image, 1)
        h, w = image.shape[:2]
        small = image
        if w > INFERENCE_WIDTH:
            scale = INFERENCE_WIDTH / w
            small = cv2.resize(image, (INFERENCE_WIDTH, max(1, round(h * scale))), interpolation=cv2.INTER_AREA)
        rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)

        self.infer_started = self.clock()
        result = None
        try:
            result = self.tracker.process(rgb)
            self.inference_errors = 0
        except Exception:
            self.inference_errors += 1
            log.exception("Tracking inference failed (%d in a row)", self.inference_errors)
            if self.inference_errors >= 3:
                self._rebuild_tracker()
        finally:
            done = self.clock()
            self.infer_ms = (done - self.infer_started) * 1000
            self.infer_started = None

        now = self.clock()
        self.frames_processed += 1
        self._frame_times = [t for t in self._frame_times if t > now - 2.0] + [now]
        if len(self._frame_times) > 1:
            self.loop_fps = (len(self._frame_times) - 1) / (self._frame_times[-1] - self._frame_times[0])
        if now - captured_at > STALE_AFTER:
            # Too old to act on: the pointer would jump to where the hand *was*.
            self.stale_frames += 1
            result = None

        self._update_position(result, w / h, now)

        if s.tracking_mode == "eye":
            landmarks, blendshapes = result if result is not None else (None, None)
            measure = eye_pose.measure(landmarks, blendshapes, w / h) if landmarks is not None else None
            if measure is None:
                self._eye_absent(now)
            else:
                self._eye_present(measure, now)
        elif s.tracking_mode == "head":
            landmarks, blendshapes = result if result is not None else (None, None)
            measure = (head_pose.measure(landmarks, blendshapes, w / h, s.head_swap_winks)
                       if landmarks is not None else None)
            if measure is None:
                self._head_absent(now)
            else:
                self._head_present(measure, now)
        elif s.tracking_mode == "sign":
            landmarks = result
            measure = None
            self._sign_frame(sign_language.sign_features(landmarks, w / h) if landmarks is not None else None, now)
        else:
            landmarks = result
            measure = hand_pose.measure(landmarks, w / h) if landmarks is not None else None
            if measure is None:
                self._hand_absent(now)
            else:
                self._hand_present(measure, now)
        self._maybe_preview(image, landmarks, measure, now)

    def _rebuild_tracker(self) -> None:
        log.warning("Rebuilding the tracker after repeated errors")
        try:
            if self.tracker is not None:
                self.tracker.close()
        except Exception:
            pass
        try:
            self.tracker = self._tracker_factory()()
            self.inference_errors = 0
        except Exception:
            log.exception("Tracker rebuild failed")

    def _update_position(self, result: Any, aspect: float, now: float) -> None:
        """Where the face is, and advice once it has been out of place for a second."""
        s = self.settings
        landmarks = result[0] if s.tracking_mode in ("eye", "head") and result is not None else None
        pose = body_position.from_landmarks(landmarks, aspect, s.mirror) if landmarks is not None else None
        if pose is None:
            self.face_pose, self._off_since, self._position_hint = None, None, ""
            return
        self.face_pose = body_position.smooth(self.face_pose, pose)
        # the head pointer copes well off-centre, so only speak up when they are a long way out
        code, text = (body_position.check(self.face_pose, self.reference_pose) if s.tracking_mode == "eye"
                      else body_position.check(self.face_pose, slack=0.3))
        if code == "ok":
            self._off_since, self._position_hint = None, ""
            return
        if self._off_since is None:
            self._off_since = now
        if now - self._off_since >= 1.0:
            self._position_hint = text

    def _hand_absent(self, now: float) -> None:
        self._hand_frames = 0
        actions = self.pinch.update(None, None, now)
        self._send(actions)
        if any(a.name == "lost" for a in actions) or self.pinch.state == "idle":
            self.filter.reset()
            self.stabilizer.reset()
        self.scroll.reset()
        self.hide.update(False, now)
        if self._camera_state == "connected":
            self._gesture, self._label = "no_hand", "Show one hand to the camera"

    def _hand_present(self, m: hand_pose.HandMeasure, now: float) -> None:
        s = self.settings
        self._hand_frames += 1
        left, top, width, height = self._desktop_rect(now)

        # Map the fingertip from the "reach" area of the frame onto the screen.
        margin = (1 - s.reach / 100) / 2
        span = max(s.reach / 100, 1e-3)
        nx = min(1.0, max(0.0, (m.index_tip[0] - margin) / span))
        ny = min(1.0, max(0.0, (m.index_tip[1] - margin) / span))

        paused = self.output.paused
        if paused and self.pinch.active:
            self._send(self.pinch.cancel())

        fist = all(state == hand_pose.FOLDED for state in m.fingers.values())
        ratio = m.pinch_ratio if s.click_enabled and not paused else None
        fx, fy = self.filter(nx, ny, now, self.pinch.approach(ratio))
        target = (left + fx * (width - 1), top + fy * (height - 1))
        pixel = (round(target[0]), round(target[1]))

        # Scrolling: only from an open, steady hand that isn't mid-pinch.
        steady = self._hand_frames >= 6
        scroll_allowed = (s.scroll_enabled and not paused and steady
                          and self.pinch.state in ("idle", "ready")
                          and m.pinch_ratio >= self.pinch.release_threshold)
        pose = hand_pose.is_scroll_pose(m, s.scroll_pose)
        notches = self.scroll.update(pose, hand_pose.scroll_anchor_y(m, s.scroll_pose), m.scale,
                                     scroll_allowed, now)

        actions = []
        if s.click_enabled and not paused and not self.scroll.active:
            actions = self.pinch.update(ratio, pixel, now, hold_still=fist)
        if self.scroll.active and self._last_cursor is not None:
            # The pointer stays where scrolling began (scrolling acts under it)
            # and eases back to the hand afterwards instead of jumping.
            position = self.stabilizer.update(target, "frozen", self._last_cursor, now)
        else:
            position = self.stabilizer.update(target, self.pinch.state, self.pinch.locked_position, now)
        position = (min(left + width - 1, max(left, position[0])), min(top + height - 1, max(top, position[1])))

        # The optional hide gesture: its own pose, held, from a calm hand.
        hide_fired = False
        if s.hide_gesture_enabled and not self.pinch.active and not self.scroll.active:
            hide_fired = self.hide.update(hand_pose.is_hide_pose(m), now)
        else:
            self.hide.update(False, now)

        self._send(actions)
        if hide_fired:
            self._release_everything()
            self.post("hide_requested", s.hide_gesture_action)
        elif self.scroll.active:
            if notches:
                self.output.scroll(notches)
        elif not paused and position != self._last_cursor:
            self.output.move(*position)
        self._last_cursor = position
        self._update_label(m, now, paused)

    def _eye_absent(self, now: float) -> None:
        self._face_frames = 0
        self.snap.reset()
        self.gaze_filter.reset()
        self.dwell.update(None, now)
        self.last_gaze_features = None     # or Re-centre would use where they looked before they left
        self._open_points.clear()
        self._blink_since = None
        self._blink_fired = False
        if self._camera_state == "connected":
            self._gesture, self._label = "no_face", "Look at the camera"

    def _eye_present(self, m: eye_pose.EyeMeasure, now: float) -> None:
        s = self.settings
        self._face_frames += 1
        self.last_gaze_offset = m.offset
        self.last_gaze_head = m.head
        self.last_gaze_blink = m.blink
        features = gaze_features(m.offset, m.head, m.per_eye, m.openness)
        self.last_gaze_features = features
        self.gaze_seq += 1
        left, top, width, height = self._desktop_rect(now)
        paused = self.output.paused
        if self.calibrating:
            self.dwell.reset()
            self._blink_since, self._last_cursor = None, None
            self._gesture, self._label = "gazing", "Calibrating"
            return

        screen_pt = self.gaze_calibration.point(features)
        if screen_pt is None:
            self.dwell.reset()
            self._blink_since = None
            self._update_eye_label(False, now, paused)
            return

        # they've shifted or leaned since calibrating: allow for it
        if self.reference_pose is not None and self.face_pose is not None:
            screen_pt = body_position.correct_gaze(screen_pt, self.reference_pose, self.face_pose, self.screen_mm)
        screen_pt = (max(0.0, min(1.0, screen_pt[0])), max(0.0, min(1.0, screen_pt[1])))
        if self._eyes_closing(m.blink, now, paused):
            return
        fx, fy = self.gaze_filter(screen_pt[0], screen_pt[1], now)
        steady = (fx, fy)                      # dwell judges steadiness on the real gaze, not the snapped point
        if s.snap_enabled:
            fx, fy = self.snap.update((fx, fy), now)
        target = (left + fx * (width - 1), top + fy * (height - 1))
        position = (min(left + width - 1, max(left, round(target[0]))),
                   min(top + height - 1, max(top, round(target[1]))))

        dwell_clicked = False
        if s.eye_click_mode in ("dwell", "both") and not paused:
            dwell_clicked = self.dwell.update(steady, now)
        else:
            self.dwell.reset()

        if not paused and position != self._last_cursor:
            self.output.move(*position)
        self._last_cursor = position
        self._open_points = [p for p in self._open_points if now - p[0] < 0.6] + [(now, position)]
        if dwell_clicked and not paused:
            self.output.click(*position)
            self.post("gesture", "click")
        self._update_eye_label(True, now, paused)

    def _eyes_closing(self, blink: float, now: float, paused: bool) -> bool:
        """The lids are down: True = leave the pointer where it is this frame.

        A closing lid drags the gaze reading down the screen, so the pointer
        goes back to where they looked just before and a deliberate blink
        (held for eye_blink_ms, not the quick ones everybody does) clicks there.
        """
        s = self.settings
        if blink <= 0.6:
            self._blink_since, self._blink_fired = None, False
            return False
        if self._blink_since is None:
            self._blink_since = now
            # the lid was already on its way down for the last few frames
            before = [p for t, p in self._open_points if now - t >= 0.12]
            point = before[-1] if before else self._last_cursor
            if point is not None and point != self._last_cursor:
                if not paused:
                    self.output.move(*point)
                self._last_cursor = point
        clicks = s.eye_click_mode in ("blink", "both")
        held = now - self._blink_since
        if clicks and not paused and not self._blink_fired and held >= s.eye_blink_ms / 1000:
            self._blink_fired = True
            if self._last_cursor is not None:
                self.output.click(*self._last_cursor)
                self.post("gesture", "click")
        # Some people's eyes read as nearly shut when they look down: don't freeze on them for good.
        if held > (s.eye_blink_ms / 1000 if clicks else 0.0) + 0.5:
            return False
        self._update_eye_label(True, now, paused)
        return True

    # -- sign-language typing -------------------------------------------------
    def reload_signs(self) -> None:
        """Called from the UI thread after the signs file changed."""
        self._reload_signs = True

    def _sign_frame(self, features: Optional[tuple[float, ...]], now: float) -> None:
        s = self.settings
        if self._reload_signs:
            self._reload_signs = False
            self.sign_book = sign_language.SignBook.from_json(load_signs_text())
            self.sign_typer.reset()
        self.last_sign_features = features
        if features is not None:
            self.sign_frame_seq += 1
            self._hand_frames += 1
        else:
            self._hand_frames = 0
        sign, confidence = self.sign_book.recognise(features)
        self.sign_seen = (sign, confidence)
        typed = self.sign_typer.update(sign, confidence, now)
        paused = self.output.paused
        if typed and not self.teaching and not paused:
            if typed == sign_language.SPACE:
                self.output.type_text(" ")
            elif typed == sign_language.DELETE:
                self.output.key("backspace")
            elif typed == sign_language.ENTER:
                self.output.key("enter")
            else:
                self.output.type_text(typed if s.sign_capitals else typed.lower())
            self.post("typed", typed)

        if not self.sign_book.taught:
            g, text = "uncalibrated", "No signs taught yet: open Sign language typing, then Teach signs"
        elif features is None:
            g, text = "no_hand", "Show your signing hand to the camera"
        elif self.teaching:
            g, text = "ready", f"Teaching, seeing {sign or '…'}"
        elif paused:
            g, text = "paused", "Paused while you use the mouse or keyboard"
        elif sign is None:
            g, text = "open", "Signing, hold a letter steady to type it"
        else:
            g, text = "pinched", f"{sign}, {int(self.sign_typer.progress(now) * 100)}%"
        self._gesture, self._label = g, text

    # -- head pointer ---------------------------------------------------------
    def recentre_head(self) -> None:
        """Called from the UI thread: absolute mode re-takes "straight ahead";
        relative mode puts the pointer back in the middle of the screen."""
        self._head_recentre = True

    def _drop_head_drag(self) -> None:
        if self._head_dragging:
            self.output.release()
            self._head_dragging = False

    def _head_absent(self, now: float) -> None:
        self._face_frames = 0
        self.snap.reset()
        self.head.reset()
        self.wink.reset()
        self.mouth.reset()
        self.smile.reset()
        self._blink_since = None
        self._blink_fired = False
        self._drop_head_drag()
        self._head_scroll_ref = None
        if self._camera_state == "connected":
            self._gesture, self._label = "no_face", "Look at the camera"

    def _head_present(self, m: head_pose.HeadMeasure, now: float) -> None:
        s = self.settings
        self._face_frames += 1
        left, top, width, height = self._desktop_rect(now)
        paused = self.output.paused

        if self._head_recentre:
            self._head_recentre = False
            self.head.recentre()
            self._head_pos = (left + width / 2, top + height / 2)
        elif paused:
            # someone has the real mouse: carry on from wherever they leave the pointer
            self._drop_head_drag()
            if self.head.mode != "absolute":
                self._head_pos = None
        if self._head_pos is None:
            try:
                cur = self.output.backend.position()
            except Exception:
                cur = None
            self._head_pos = (float(cur[0]), float(cur[1])) if cur else (left + width / 2, top + height / 2)
        here = (round(self._head_pos[0]), round(self._head_pos[1]))

        # A held smile: pause/resume, or a click of its own.
        if s.head_smile_action != "off" and self.smile.update(m.smile, now) == "start":
            if s.head_smile_action == "pause":
                self._head_paused = not self._head_paused
                self._drop_head_drag()
                self.head.reset()
                self.post("gesture", "paused" if self._head_paused else "resumed")
            elif not paused and not self._head_paused:
                if s.head_smile_action == "double_click":
                    self.output.click(*here)
                    self.output.click(*here)
                else:
                    self.output.right_click(*here)
                self.post("gesture", "click")
        if self._head_paused:
            self._gesture, self._label = "paused", "Paused, smile again to resume"
            return

        # Clicks: a one-eyed wink (left = left click, right = right click), or a long blink.
        click: Optional[str] = None
        blinking = False
        if s.head_click == "wink":
            click = self.wink.update(m.wink_left, m.wink_right, now)
        else:
            both = min(m.wink_left, m.wink_right)
            blinking = both > 0.5
            if both > 0.6:
                if self._blink_since is None:
                    self._blink_since = now
                elif not self._blink_fired and now - self._blink_since >= max(0.35, s.head_wink_ms / 1000 * 2):
                    click, self._blink_fired = "left", True
            elif both < 0.3:
                self._blink_since, self._blink_fired = None, False

        # The mouth: drag while open, scroll by nodding while open, or click.
        mouth_event = self.mouth.update(m.mouth_open, now) if s.head_mouth_action != "off" else None
        scrolling = s.head_mouth_action == "scroll" and self.mouth.active
        if mouth_event == "start":
            if s.head_mouth_action == "drag" and not paused:
                self.output.press(*here)
                self._head_dragging = True
                self.post("gesture", "mouse_down")
            elif s.head_mouth_action == "click" and not paused:
                click = click or "left"
            elif s.head_mouth_action == "scroll":
                self._head_scroll_ref = m.nose[1]
        elif mouth_event == "end":
            if self._head_dragging:
                self.output.release()
                self._head_dragging = False
                self.post("gesture", "mouse_up")
            self._head_scroll_ref = None

        if scrolling and self._head_scroll_ref is not None and not paused:
            # nod down to scroll down: how far from where the mouth opened sets the speed
            tilt = m.nose[1] - self._head_scroll_ref
            if abs(tilt) > 0.06:
                self.output.scroll(-(tilt - math.copysign(0.06, tilt)) * 6 * (s.head_speed / 45))

        # The pointer. Held still while a wink, blink or mouth gesture is
        # starting, and while scrolling, so the gesture lands where you aimed.
        frozen = self.wink.closing or self.mouth.pending or blinking or scrolling
        step = self.head.update(m.nose, now, frozen=frozen)
        if step is not None:
            if self.head.mode == "absolute":
                self._head_pos = (left + step[0] * (width - 1), top + step[1] * (height - 1))
            else:
                self._head_pos = (self._head_pos[0] + step[0] * width, self._head_pos[1] + step[1] * width)
        self._head_pos = (min(left + width - 1, max(left, self._head_pos[0])),
                          min(top + height - 1, max(top, self._head_pos[1])))
        position = (round(self._head_pos[0]), round(self._head_pos[1]))
        if s.snap_enabled and not self._head_dragging:
            # snap in screen fractions, so the strength means the same on any screen
            sx, sy = self.snap.update(((self._head_pos[0] - left) / max(1, width - 1),
                                       (self._head_pos[1] - top) / max(1, height - 1)), now)
            position = (round(left + sx * (width - 1)), round(top + sy * (height - 1)))
        if not paused and position != self._last_cursor:
            self.output.move(*position)
        self._last_cursor = position

        if click and not paused:
            if click == "right":
                self.output.right_click(*position)
            else:
                self.output.click(*position)
            self.post("gesture", "click")

        if paused:
            g, text = "paused", "Paused while you use the mouse"
        elif self._head_dragging:
            g, text = "dragging", "Dragging, close your mouth to drop"
        elif scrolling:
            g, text = "scrolling", "Scrolling, nod up or down; close your mouth to stop"
        elif self.wink.closing:
            g, text = "pinched", "Wink…"
        else:
            g, text = "tracking", "Head pointer, wink to click" if s.head_click == "wink" else "Head pointer, long blink to click"
        self._gesture, self._label = g, text

    def _update_eye_label(self, calibrated: bool, now: float, paused: bool) -> None:
        if paused:
            g, text = "paused", "Paused while you use the mouse"
        elif not calibrated:
            g, text = "uncalibrated", "Not calibrated yet: open Eye gaze, then Calibrate"
        elif self.dwell.progress(now) > 0:
            g, text = "dwelling", f"Hold your gaze… {int(self.dwell.progress(now) * 100)}%"
        else:
            g, text = "gazing", "Tracking your gaze"
        self._gesture, self._label = g, text

    def _send(self, actions) -> None:
        for a in actions:
            if a.name == "click":
                self.output.click(a.x, a.y)
            elif a.name == "mouse_down":
                self.output.press(a.x, a.y)
            elif a.name == "mouse_up":
                self.output.release()
            elif a.name == "pinch_started":
                self.output.move(a.x, a.y)   # the pointer sits on the locked point
            if a.name in ("click", "mouse_down", "mouse_up", "cancelled"):
                self.post("gesture", a.name)

    def _release_everything(self) -> None:
        self._send(self.pinch.cancel())
        self.scroll.reset()
        self.hide.reset()
        self.dwell.reset()
        self.mouth.reset()
        self._head_dragging = False
        self.output.release_all()

    def _update_label(self, m: hand_pose.HandMeasure, now: float, paused: bool) -> None:
        state = self.pinch.state
        if paused:
            g, text = "paused", "Paused while you use the mouse"
        elif self.scroll.active:
            g, text = "scrolling", "Scrolling, move up or down; lower your fingers to stop"
        elif self.hide.progress(now) > 0:
            g, text = "hide", f"Hold to hide Finger Mouse… {int(self.hide.progress(now) * 100)}%"
        elif state == "dragging":
            g, text = "dragging", "Dragging, open your fingers to drop"
        elif state in ("closing", "pressed"):
            g, text = "pinched", ("Pinch locked, release to click, hold to drag"
                                  if self.settings.drag_enabled else "Clicked")
        elif state == "ready":
            g, text = "ready", "Ready, pinch thumb and index to click"
        elif not self.settings.click_enabled:
            g, text = "pointing", "Pointing (clicking is off)"
        else:
            g, text = "open", "Open thumb and index to get ready"
        self._gesture, self._label = g, text

    # -- preview & snapshot -------------------------------------------------
    def _maybe_preview(self, image: np.ndarray, landmarks, m, now: float) -> None:
        if now - self._last_preview < 1 / PREVIEW_FPS:
            self._publish()
            return
        self._last_preview = now
        s = self.settings
        h, w = image.shape[:2]
        width = max(160, min(960, int(self.preview_width)))
        preview = cv2.resize(image, (width, max(1, round(h * width / w))), interpolation=cv2.INTER_AREA)
        ph, pw = preview.shape[:2]
        if s.tracking_mode == "eye":
            if landmarks is not None and s.show_landmarks:
                color = {"dwelling": (60, 220, 120), "gazing": (255, 200, 60)}.get(self._gesture, (180, 180, 180))
                draw_eye_points(preview, landmarks, color)
        elif s.tracking_mode == "sign":
            if landmarks is not None and s.show_landmarks:
                draw_landmarks(preview, landmarks)
            seen, _conf = self.sign_seen
            if seen is not None:
                text = {"SPACE": "space", "DELETE": "delete", "ENTER": "enter"}.get(seen, seen)
                big = 1.6 if len(text) == 1 else 0.9
                cv2.putText(preview, text, (pw - (70 if len(text) == 1 else 130), ph - 24), cv2.FONT_HERSHEY_SIMPLEX,
                            big, (60, 220, 120), 3, cv2.LINE_AA)
                bar = int((pw - 20) * self.sign_typer.progress(now))
                cv2.rectangle(preview, (10, ph - 8), (10 + bar, ph - 4), (60, 220, 120), -1)
        elif s.tracking_mode == "head":
            if landmarks is not None and s.show_landmarks:
                color = {"pinched": (60, 220, 120), "dragging": (60, 180, 255), "scrolling": (60, 180, 255),
                         "tracking": (255, 200, 60)}.get(self._gesture, (180, 180, 180))
                draw_eye_points(preview, landmarks, (200, 200, 200))
                nose = (int(landmarks[head_pose.NOSE_TIP].x * pw), int(landmarks[head_pose.NOSE_TIP].y * ph))
                cv2.circle(preview, nose, 5, color, -1, cv2.LINE_AA)
                cv2.circle(preview, nose, 9, color, 1, cv2.LINE_AA)
        else:
            if landmarks is not None and s.show_landmarks:
                draw_landmarks(preview, landmarks)
            if landmarks is not None and m is not None:
                color = {"pinched": (60, 220, 120), "dragging": (60, 180, 255), "ready": (255, 200, 60)}.get(
                    self._gesture, (180, 180, 180))
                a = (int(landmarks[4].x * pw), int(landmarks[4].y * ph))
                b = (int(landmarks[8].x * pw), int(landmarks[8].y * ph))
                cv2.line(preview, a, b, color, 2, cv2.LINE_AA)
                # The reach area: the part of the frame that spans the screen.
                margin = (1 - s.reach / 100) / 2
                cv2.rectangle(preview, (int(margin * pw), int(margin * ph)),
                              (int((1 - margin) * pw), int((1 - margin) * ph)), (90, 90, 90), 1, cv2.LINE_AA)
        if s.show_gesture_state:
            cv2.rectangle(preview, (0, 0), (pw, 30), (0, 0, 0), -1)
            cv2.putText(preview, self._label[:70], (10, 21), cv2.FONT_HERSHEY_SIMPLEX, 0.55,
                        (240, 240, 240), 1, cv2.LINE_AA)
        self._preview_seq += 1
        self._publish(cv2.cvtColor(preview, cv2.COLOR_BGR2RGB))

    def _camera_fps(self, g: Optional[FrameGrabber]) -> float:
        """Frames per second arriving from the camera, over the last ~2 s."""
        if g is None:
            return 0.0
        now = self.clock()
        self._camera_samples = [(t, n) for t, n in getattr(self, "_camera_samples", []) if t > now - 2.0]
        self._camera_samples.append((now, g.frames))
        (t0, n0), (t1, n1) = self._camera_samples[0], self._camera_samples[-1]
        return round((n1 - n0) / (t1 - t0), 1) if t1 > t0 and n1 >= n0 else 0.0

    def _publish(self, preview: Optional[np.ndarray] = None) -> None:
        g = self.grabber
        caps = g.capabilities if g else None
        self.view = View(
            preview=preview if preview is not None else self.view.preview,
            preview_seq=self._preview_seq,
            cursor=self._last_cursor,
            gesture=self._gesture,
            label=self._label,
            tracked=self._hand_frames > 0 or self._face_frames > 0,
            camera_state=self._camera_state,
            camera_detail=caps if caps is not None else self._camera_detail,
            position_hint=self._position_hint,
            diagnostics={
                "camera_fps": self._camera_fps(g),
                "frames": g.frames if g else 0,
                "dropped": g.dropped if g else 0,
                "frame_age_ms": round((g.latest_age() or 0) * 1000) if g else None,
                "inference_ms": round(self.infer_ms, 1),
                "tracking_fps": round(self.loop_fps, 1),
                "stale": self.stale_frames,
                "output_queue": self.output.queue_depth(),
                "output_errors": self.output.errors,
            },
        )
