"""The whole tracking loop with a scripted camera and hand, and a recording mouse.

Each scenario is a list of frames: a hand (landmarks), ``None`` for a frame
with no hand, ``GAP`` for no frame at all (a stalled camera), ``BOOM`` for a
frame the hand tracker throws on, or ``(hand, age)`` for a frame that was
already ``age`` seconds old when it arrived. The engine, the gesture code
and the real PointerOutput thread all run for real; only the camera, the
model and the OS mouse are stand-ins.
"""

import time

import numpy as np
import pytest

from app_settings import Settings
from camera import CameraCapabilities, Frame
from handgen import index_tip_at, make_hand
from pointer_output import PointerOutput
from test_pointer_output import Recorder, settle
from tracking_engine import TrackingEngine

GAP, BOOM = "gap", "boom"
FPS = 30


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class Script:
    """Shared by the fake camera (which advances it) and the fake model."""

    def __init__(self, frames, clock):
        self.frames = list(frames)
        self.clock = clock
        self.current = None
        self.engine = None
        self.before_frame = None   # optional hook(frames_left)
        self.output = None


def make_fakes(script):
    grabbers = []
    trackers = []

    class FakeTracker:
        def __init__(self):
            trackers.append(self)

        def process(self, rgb):
            if script.current == BOOM:
                raise RuntimeError("inference failed")
            return script.current

        def close(self):
            pass

    class FakeGrabber:
        def __init__(self, source, on_status):
            self.on_status = on_status
            self.capabilities = CameraCapabilities(640, 360, 30.0, "fake")
            self.frames = self.dropped = 0
            self.connected = False
            self.stopped = False
            self.last = None
            self.requests = []
            grabbers.append(self)

        def start(self):
            self.connected = True
            self.on_status("connected", self.capabilities)

        def stop(self):
            self.stopped = True

        def is_alive(self):
            return not self.stopped

        def request(self, command, value=None):
            self.requests.append((command, value))

        def latest_age(self):
            return None if self.last is None else script.clock.now - self.last

        def wait_frame(self, after_seq, timeout):
            if not script.frames:
                # Let the pointer thread finish what was decided before
                # stopping: stopping deliberately drops queued commands.
                if script.output is not None:
                    settle(script.output)
                script.engine.stop()
                return None
            if script.before_frame:
                script.before_frame(len(script.frames))
            item = script.frames.pop(0)
            if item == GAP:
                script.clock.now += timeout
                return None
            script.clock.now += 1 / FPS
            age = 0.0
            if isinstance(item, tuple):
                item, age = item
            script.current = item
            self.last = script.clock.now - age
            self.frames += 1
            if self.frames <= after_seq:      # like the real one: only a frame newer than that will do
                return None
            return Frame(np.zeros((360, 640, 3), np.uint8), self.last, self.frames)

    return FakeGrabber, FakeTracker, grabbers, trackers


def run(frames, settings=None, **kw):
    clock = Clock()
    script = Script(frames, clock)
    FakeGrabber, FakeTracker, grabbers, trackers = make_fakes(script)
    backend = Recorder()
    output = PointerOutput(backend)
    output.start()
    engine = TrackingEngine(settings or Settings(), output, [], tracker_factory=FakeTracker,
                            grabber_factory=FakeGrabber, clock=clock)
    script.engine = engine
    script.output = output
    engine.start()
    engine.join(10)
    assert not engine.is_alive(), "engine didn't stop"
    settle(output)
    output.stop()
    events = []
    while not engine.events.empty():
        events.append(engine.events.get())
    return backend.calls, output, events, grabbers, trackers


def hand(x=0.5, y=0.5, pinch=0.9, extended=("index", "middle", "ring", "pinky")):
    return index_tip_at(make_hand(extended, pinch=pinch), x, y)


def of(calls, kind):
    return [c for c in calls if c[0] == kind]


def screen(x, y):
    """Where a fingertip at frame (x, y) lands with default reach on a 1000×800 desktop."""
    nx, ny = (x - 0.1) / 0.8, (y - 0.1) / 0.8
    return nx * 999, ny * 799


# ---------------------------------------------------------------------------

def test_quick_pinch_clicks_where_the_pinch_began_not_where_the_hand_drifted():
    frames = [hand() for _ in range(15)]                                   # settle, arm
    frames += [hand(pinch=0.30), hand(pinch=0.15)]                         # crossing (ratio ≈ 0.17)
    frames += [hand(0.53 + 0.01 * i, 0.53, pinch=0.1) for i in range(4)]   # pinching drags the tip
    frames += [hand(0.58, 0.56) for _ in range(5)]                         # release, moved away
    calls, output, events, *_ = run(frames)
    downs, ups = of(calls, "down"), of(calls, "up")
    assert len(downs) == 1 and len(ups) == 1                               # exactly one click
    x, y = downs[0][1:]
    ex, ey = screen(0.5, 0.5)
    assert abs(x - ex) <= 3 and abs(y - ey) <= 3                           # at the pinch start…
    drift_x, _ = screen(0.56, 0.53)
    assert abs(x - drift_x) > 40                                           # …not where it drifted
    assert ("gesture", "click") in events
    assert not output.button_down


def test_pinch_and_hold_drags_then_drops():
    frames = [hand() for _ in range(15)]
    frames += [hand(pinch=0.1) for _ in range(16)]                         # held 0.53 s > 0.42 s
    frames += [hand(0.5 + 0.01 * i, 0.5, pinch=0.1) for i in range(1, 11)] # drag right
    frames += [hand(0.6, 0.5) for _ in range(5)]                           # open: drop
    calls, output, events, *_ = run(frames)
    kinds = [c[0] for c in calls]
    first_down = kinds.index("down")
    assert kinds.count("down") == 1 and kinds.count("up") == 1
    assert kinds.index("up") > first_down
    drag_moves = [c for c in calls[first_down:] if c[0] == "move" and c[3]]
    assert drag_moves, "movement while held must be sent as dragging"
    assert drag_moves[-1][1] > calls[first_down][1] + 50                   # it really moved
    assert ("gesture", "mouse_down") in events and ("gesture", "mouse_up") in events
    assert not output.button_down


def test_losing_the_hand_mid_drag_releases_the_button():
    frames = [hand() for _ in range(15)] + [hand(pinch=0.1) for _ in range(20)] + [None] * 15
    calls, output, *_ = run(frames)
    kinds = [c[0] for c in calls]
    assert kinds.count("down") == 1
    assert kinds[-1] == "up"
    assert not output.button_down


def test_a_stalled_camera_releases_the_mouse_and_restarts_capture():
    frames = [hand() for _ in range(15)] + [hand(pinch=0.1) for _ in range(20)]
    frames += [GAP] * 16                                                   # 3.2 s with no frames
    frames += [hand() for _ in range(5)]
    calls, output, events, grabbers, _ = run(frames)
    kinds = [c[0] for c in calls]
    assert kinds.count("down") == 1 and "up" in kinds[kinds.index("down"):]
    assert len(grabbers) >= 2, "the camera should have been restarted"
    assert grabbers[0].stopped
    assert any(e[0] == "camera" and e[1][0] == "reconnecting" for e in events)


def test_inference_errors_rebuild_the_tracker_and_tracking_continues():
    frames = [hand() for _ in range(5)] + [BOOM] * 3 + [hand(0.3, 0.3) for _ in range(10)]
    calls, output, events, _, trackers = run(frames)
    assert len(trackers) == 2
    moves = of(calls, "move")
    ex, ey = screen(0.3, 0.3)
    assert abs(moves[-1][1] - ex) < 30 and abs(moves[-1][2] - ey) < 30     # still following the hand
    assert not any(e[0] == "fatal" for e in events)


def test_stale_results_never_click():
    frames = [(hand(), 1.0) for _ in range(15)]
    frames += [(hand(pinch=0.1), 1.0) for _ in range(3)] + [(hand(), 1.0) for _ in range(5)]
    calls, *_ = run(frames)
    assert of(calls, "down") == []
    assert of(calls, "move") == []                                         # nor move to old positions


def test_two_finger_scroll_scrolls_without_clicking_or_moving():
    scroll = ("index", "middle")
    frames = [hand(0.5, 0.5, extended=scroll) for _ in range(12)]          # hold the pose: enters
    frames += [hand(0.5, 0.5 - 0.01 * i, extended=scroll) for i in range(1, 16)]   # move up
    calls, output, *_ = run(frames)
    wheel = of(calls, "wheel")
    assert wheel and sum(c[1] for c in wheel) > 0                          # up = scroll up
    assert of(calls, "down") == []
    moves_after_entry = [c for c in calls[calls.index(wheel[0]):] if c[0] == "move"]
    assert moves_after_entry == []                                         # the pointer held still


def test_pointing_hand_moves_the_pointer_and_never_scrolls():
    frames = [hand(0.5 - 0.005 * i, 0.5 - 0.01 * i, extended=("index",)) for i in range(30)]
    calls, *_ = run(frames)
    assert of(calls, "wheel") == []
    assert len(of(calls, "move")) > 10


def test_switching_camera_releases_first():
    frames = [hand() for _ in range(15)] + [hand(pinch=0.1) for _ in range(20)]
    frames += [hand(pinch=0.1) for _ in range(5)]
    clock = Clock()
    script = Script(frames, clock)
    FakeGrabber, FakeTracker, grabbers, _ = make_fakes(script)
    backend = Recorder()
    output = PointerOutput(backend)
    output.start()
    engine = TrackingEngine(Settings(), output, [], tracker_factory=FakeTracker,
                            grabber_factory=FakeGrabber, clock=clock)
    script.engine = engine
    script.output = output

    def switch_mid_drag(frames_left):
        if frames_left == 5:
            engine.update_settings(Settings(camera="cv:3"))

    script.before_frame = switch_mid_drag
    engine.start()
    engine.join(10)
    settle(output)
    output.stop()
    kinds = [c[0] for c in backend.calls]
    assert kinds.count("down") == 1 and "up" in kinds[kinds.index("down"):]
    assert len(grabbers) == 2 and grabbers[0].stopped


def _eye_calibration_json():
    """A calibration where a centred gaze offset (0, 0) maps to screen centre."""
    from gesture_state import GazeCalibration

    def true_screen(offset):
        x, y = offset
        return (0.5 + 0.4 * x, 0.5 + 0.4 * y)

    grid = [-0.8, 0.0, 0.8]
    cal = GazeCalibration()
    cal.fit([((x, y), true_screen((x, y))) for x in grid for y in grid])
    return cal.to_json()


def test_eye_mode_moves_the_pointer_by_calibrated_gaze_and_clicks_by_dwelling():
    from test_eye_pose import landmarks as eye_landmarks

    settings = Settings(tracking_mode="eye", eye_calibration=_eye_calibration_json(),
                        eye_dwell_ms=100, eye_dwell_radius=10)
    gaze_frame = [eye_landmarks(), {}]   # a centred gaze -> calibrated to screen centre
    frames = [gaze_frame] * 20           # 0.67 s: comfortably past the 100 ms dwell
    calls, output, events, *_ = run(frames, settings=settings)
    moves = of(calls, "move")
    assert moves, "the pointer never moved"
    # Eye mode maps the calibrated screen fraction straight onto the desktop
    # (no "reach" margin, unlike hand mode's screen() helper above), offset
    # (0, 0) is calibrated to screen fraction (0.5, 0.5), i.e. the centre of
    # the 1000x800 test desktop.
    ex, ey = 0.5 * 999, 0.5 * 799
    x, y = moves[-1][1], moves[-1][2]
    assert abs(x - ex) <= 3 and abs(y - ey) <= 3
    assert of(calls, "down") and of(calls, "up"), "dwelling never clicked"
    assert ("gesture", "click") in events


def test_eye_mode_without_calibration_tracks_but_never_clicks():
    from test_eye_pose import landmarks as eye_landmarks

    settings = Settings(tracking_mode="eye", eye_dwell_ms=100)   # eye_calibration left blank
    frames = [[eye_landmarks(), {}]] * 20
    calls, output, events, *_ = run(frames, settings=settings)
    assert not of(calls, "move")
    assert not of(calls, "down")


def test_eye_mode_losing_the_face_resets_the_dwell():
    from test_eye_pose import landmarks as eye_landmarks

    settings = Settings(tracking_mode="eye", eye_calibration=_eye_calibration_json(),
                        eye_dwell_ms=200, eye_dwell_radius=10)
    frames = [[eye_landmarks(), {}]] * 5   # part-way into a dwell
    frames += [None] * 3                   # the face is lost: the dwell must restart
    frames += [[eye_landmarks(), {}]] * 5
    calls, *_ = run(frames, settings=settings)
    assert not of(calls, "down"), "a lost face should not let a click carry over"


def test_hide_gesture_only_when_enabled():
    hide = [hand(extended=("middle",)) for _ in range(60)]                  # 2 s of the pose
    _, _, events, *_ = run(hide)
    assert not any(e[0] == "hide_requested" for e in events)
    on = Settings(hide_gesture_enabled=True, hide_gesture_confirmed=True, hide_gesture_action="minimize")
    _, output, events, *_ = run([hand(extended=("middle",)) for _ in range(60)], settings=on)
    assert ("hide_requested", "minimize") in events
    assert not output.button_down


# -- head pointer -------------------------------------------------------------

def test_head_mode_steers_with_the_nose_winks_to_click_and_drags_with_the_mouth():
    from test_head import face

    settings = Settings(tracking_mode="head", head_smoothing=0, head_dead_zone=0, head_wink_ms=100)
    frames = [[face(nose=(0.5, 0.55)), {}]] * 5
    frames += [[face(nose=(0.5 + 0.004 * i, 0.55)), {}] for i in range(1, 21)]          # turn right
    held = face(nose=(0.58, 0.55))
    # a wink with the person's right eye: in the mirrored picture MediaPipe calls it the face's left
    frames += [[held, {"eyeBlinkLeft": 0.9, "eyeBlinkRight": 0.05}]] * 8 + [[held, {}]] * 3
    frames += [[held, {"eyeBlinkLeft": 0.9, "eyeBlinkRight": 0.9}]] * 8 + [[held, {}]] * 3   # a blink: nothing
    frames += [[held, {"jawOpen": 0.7}]] * 6                                                # mouth open: press
    frames += [[face(nose=(0.58 - 0.004 * i, 0.55)), {"jawOpen": 0.7}] for i in range(1, 11)]   # drag left
    frames += [[face(nose=(0.54, 0.55)), {}]] * 4                                           # close: drop
    calls, output, events, *_ = run(frames, settings=settings)

    xs = [c[1] for c in of(calls, "move")]
    assert xs and max(xs) > xs[0] + 50, "turning the head didn't move the pointer right"
    assert len(of(calls, "right_click")) == 1, "a right-eye wink should right-click once"
    assert not of(calls, "click_left_extra")
    downs, ups = of(calls, "down"), of(calls, "up")
    assert len(downs) == 1 and len(ups) == 1, "mouth open/close should press then release once"
    assert ("gesture", "mouse_down") in events and ("gesture", "mouse_up") in events


def test_head_mode_losing_the_face_drops_a_drag():
    from test_head import face

    settings = Settings(tracking_mode="head", head_smoothing=0)
    frames = [[face(), {}]] * 3 + [[face(), {"jawOpen": 0.8}]] * 8 + [None] * 3
    calls, *_ = run(frames, settings=settings)
    assert len(of(calls, "down")) == 1 and len(of(calls, "up")) == 1


# -- sign-language typing -------------------------------------------------------

def test_sign_mode_types_a_held_letter_once_and_maps_delete_to_backspace(monkeypatch):
    import random
    import tracking_engine
    from sign_language import SignBook
    from test_sign_language import examples

    rng = random.Random(9)
    book = SignBook()
    for sign in ("B", "U", "W", "I"):
        book.teach(sign, examples(sign, rng))
    book.teach("DELETE", examples("A", rng))          # a fist stands in for the delete sign
    monkeypatch.setattr(tracking_engine, "load_signs_text", lambda: book.to_json())

    settings = Settings(tracking_mode="sign", sign_hold_ms=300)
    hold = lambda pose, n: [make_hand(**pose)] * n
    frames = hold(dict(extended=("index", "middle")), 25)                 # U, held ~0.8 s
    frames += [None] * 12                                                 # hand away: releases
    frames += hold(dict(extended=("pinky",)), 25)                         # I
    frames += hold(dict(extended=()), 25)                                 # fist = DELETE
    calls, output, events, *_ = run(frames, settings=settings)

    typed = [c for c in calls if c[0] in ("type", "key")]
    assert typed == [("type", "u"), ("type", "i"), ("key", "backspace")], typed
    assert ("typed", "U") in events and ("typed", "DELETE") in events
    assert not of(calls, "move"), "sign mode must never move the pointer"


def test_sign_mode_with_nothing_taught_types_nothing(monkeypatch):
    import tracking_engine

    monkeypatch.setattr(tracking_engine, "load_signs_text", lambda: "")
    calls, *_ = run([make_hand(extended=("index",))] * 30, settings=Settings(tracking_mode="sign"))
    assert not [c for c in calls if c[0] in ("type", "key")]


# -- found in the December 2026 audit -------------------------------------------

def direct(**settings):
    """An engine to hand measurements to, one by one, without a camera."""
    class Out:
        paused = False

        def __init__(self):
            self.calls = []
            self.real = (500, 400)
            self.backend = self

        def desktop_rect(self, _mode):
            return (0, 0, 1000, 800)

        def position(self):
            return self.real

        def __getattr__(self, name):
            if name.startswith("__"):
                raise AttributeError(name)
            return lambda *a: self.calls.append((name,) + a)

    out, clock = Out(), Clock()
    engine = TrackingEngine(Settings(**settings), out, [], clock=clock)
    engine._camera_state = "connected"
    return engine, out


def test_tracking_carries_on_at_once_after_the_camera_restarts():
    """Each grabber counts from the start; the engine used to wait for it to pass the old count."""
    frames = [hand(0.4 + i * 0.002) for i in range(60)] + [GAP] * 20 + [hand(0.6 - i * 0.004) for i in range(30)]
    calls, _out, _events, grabbers, _ = run(frames)
    assert len(grabbers) >= 2
    moves = of(calls, "move")
    assert moves[-1][1] < max(m[1] for m in moves) - 50, "nothing moved after the restart"


def eyes(x, y, blink=0.0):
    import eye_pose
    return eye_pose.EyeMeasure((x, y), blink, blink, blink, 0.15, (0.0, 0.0), ((x, y), (x, y)), 0.3)


def test_a_deliberate_blink_clicks_where_they_looked_not_where_the_lid_dragged_it():
    e, out = direct(tracking_mode="eye", eye_calibration=_eye_calibration_json(), eye_click_mode="blink", eye_smoothing=0)
    t = 0.0
    for _ in range(30):
        e._eye_present(eyes(0.0, -0.5), t := t + 1 / 30)
    for i, b in enumerate((0.2, 0.5)):                     # the lid on its way down
        e._eye_present(eyes(0.0, -0.2 + i * 0.4, b), t := t + 1 / 30)
    for _ in range(12):
        e._eye_present(eyes(0.0, 0.9, 0.95), t := t + 1 / 30)
    clicks = of(out.calls, "click")
    assert len(clicks) == 1
    assert abs(clicks[0][1] - 500) < 15 and abs(clicks[0][2] - 0.3 * 799) < 15


def test_the_pointer_and_clicks_rest_while_calibrating():
    e, out = direct(tracking_mode="eye", eye_calibration=_eye_calibration_json(), eye_dwell_ms=300)
    e.calibrating = True
    for i in range(60):
        e._eye_present(eyes(0.0, 0.0), i / 30)
    assert not out.calls and e._last_cursor is None and e.last_gaze_features is not None
    e._eye_absent(3.0)
    assert e.last_gaze_features is None


def test_the_edges_stay_reachable_after_shifting_in_the_seat():
    import body_position as bp
    e, out = direct(tracking_mode="eye", eye_calibration=_eye_calibration_json(), eye_smoothing=0)
    e.reference_pose, e.face_pose = bp.FacePose(0, 1, 0.15), bp.FacePose(1, 1, 0.15)     # 63 mm to the right
    for i in range(30):
        e._eye_present(eyes(-1.7, 0.0), i / 30)            # past the left edge, before allowing for the shift
    assert of(out.calls, "move")[-1][1] < 10


def head(nose=0.0, mouth=0.0, smile=0.0):
    import head_pose
    return head_pose.HeadMeasure((nose, 0.0), 0.15, 0.0, 0.0, mouth, smile)


def test_changing_what_the_mouth_or_smile_does_lets_go_of_what_it_was_doing():
    e, out = direct(tracking_mode="head")
    for i in range(10):
        e._head_present(head(mouth=0.8), i / 30)
    assert of(out.calls, "press") and not of(out.calls, "release")
    e.update_settings(Settings(tracking_mode="head", head_mouth_action="off"))
    e._apply_pending_settings()
    assert of(out.calls, "release")

    e, out = direct(tracking_mode="head", head_smile_action="pause")
    for i in range(20):
        e._head_present(head(smile=0.9), i / 30)
    assert e._head_paused
    e.update_settings(Settings(tracking_mode="head", head_smile_action="off"))
    e._apply_pending_settings()
    assert not e._head_paused


def test_the_head_pointer_carries_on_from_where_a_helper_left_the_mouse():
    e, out = direct(tracking_mode="head", head_smoothing=0, head_dead_zone=0)
    for i in range(5):
        e._head_present(head(), i / 30)
    out.paused, out.real = True, (900, 100)
    for i in range(5, 15):
        e._head_present(head(), i / 30)
    out.paused = False
    out.calls.clear()
    e._head_present(head(0.01), 0.5)
    x, y = out.calls[-1][1:3]
    assert abs(x - 900) < 60 and abs(y - 100) < 10
