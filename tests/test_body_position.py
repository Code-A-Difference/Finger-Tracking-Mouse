"""Where the person sits, what that does to eye gaze and the head pointer, and
the plain choices that replaced the sliders. No camera needed."""

import pytest

import app_settings
import body_position
import head_pose
from app_settings import PRESETS, Settings, preset_of
from body_position import FacePose


class L:
    def __init__(self, x, y):
        self.x, self.y = x, y


def face(cx=0.5, cy=0.47, gap=0.16, aspect=4 / 3):
    """Landmarks for a face centred on (cx, cy), eyes ``gap`` picture-heights apart."""
    pts = [L(0.0, 0.0) for _ in range(478)]
    half, eye = gap / 2 / aspect, 0.02 / aspect
    pts[33], pts[133] = L(cx - half - eye, cy), L(cx - half + eye, cy)
    pts[263], pts[362] = L(cx + half + eye, cy), L(cx + half - eye, cy)
    pts[1] = L(cx, cy + gap * 0.6)
    pts[61], pts[291] = L(cx - 0.05, cy + gap), L(cx + 0.05, cy + gap)
    pts[13], pts[14] = L(cx, cy + gap), L(cx, cy + gap)
    return pts


GOOD = FacePose(0.0, -0.2, 0.16)


def test_pose_is_measured_from_the_middle_and_follows_the_mirror_setting():
    middle = body_position.from_landmarks(face(), 4 / 3)
    right = body_position.from_landmarks(face(cx=0.62), 4 / 3)
    assert middle.x == pytest.approx(0, abs=1e-6) and middle.scale == pytest.approx(0.16)
    assert right.x > 0.9
    assert body_position.from_landmarks(face(cx=0.62), 4 / 3, mirrored=False).x == pytest.approx(-right.x)


@pytest.mark.parametrize("pose, code", [
    (GOOD, "ok"),
    (FacePose(0.0, -0.2, 0.35), "too_close"),
    (FacePose(0.0, -0.2, 0.07), "too_far"),
    (FacePose(-2.0, -0.2, 0.16), "left"),
    (FacePose(2.0, -0.2, 0.16), "right"),
    (FacePose(0.0, 2.0, 0.16), "low"),
    (None, "no_face"),
])
def test_advice_says_which_way_to_move(pose, code):
    got, text = body_position.check(pose)
    assert got == code
    assert bool(text) == (code != "ok")


def test_advice_is_relative_to_where_they_sat_when_calibrating():
    off_centre = FacePose(2.0, -0.2, 0.16)
    assert body_position.check(off_centre, off_centre)[0] == "ok"
    assert body_position.check(FacePose(0.0, -0.2, 0.16), off_centre)[0] == "left"
    assert body_position.check(FacePose(2.0, -0.2, 0.22), off_centre)[0] == "too_close"


def test_gaze_is_unchanged_when_they_have_not_moved():
    assert body_position.correct_gaze((0.3, 0.7), GOOD, GOOD) == pytest.approx((0.3, 0.7))


def test_shifting_sideways_moves_the_pointer_the_same_way_by_the_same_distance():
    moved = FacePose(0.5, -0.2, 0.16)                  # half an eye gap, about 31 mm, to their right
    x, y = body_position.correct_gaze((0.4, 0.5), GOOD, moved, screen_mm=(315, 200))
    assert x == pytest.approx(0.4 + 31.5 / 315) and y == pytest.approx(0.5)


def test_leaning_closer_pulls_gaze_towards_the_point_straight_ahead():
    closer = FacePose(0.0, -0.2, 0.20)
    x, _ = body_position.correct_gaze((0.9, 0.5), GOOD, closer)
    assert 0.5 < x < 0.9
    assert body_position.correct_gaze((0.5, 0.5), GOOD, closer)[0] == pytest.approx(0.5)


def test_a_bad_reading_can_never_throw_the_pointer_far():
    x, y = body_position.correct_gaze((0.5, 0.5), GOOD, FacePose(15, 15, 0.9))
    assert abs(x - 0.5) <= 0.25 and abs(y - 0.5) <= 0.25


def test_leaning_in_does_not_move_the_head_pointer():
    """The same head, off to one side, seen from two distances: nothing moved sideways."""
    far = head_pose.measure(face(cx=0.55, cy=0.5, gap=0.16), {}, 4 / 3)
    near = head_pose.measure(face(cx=0.5 + 0.05 * 1.25, cy=0.5, gap=0.20), {}, 4 / 3)
    assert near.nose[0] == pytest.approx(far.nose[0], abs=0.01)


def test_saved_position_survives_a_round_trip_and_rubbish_is_dropped():
    assert body_position.from_text(body_position.to_text(GOOD)) == pytest.approx(GOOD) or \
        body_position.from_text(body_position.to_text(GOOD)) == GOOD
    for bad in ("", "1,2", "a,b,c", "nan,0,0.2", "0,0,0"):
        assert body_position.from_text(bad) is None
    assert Settings().copy(eye_reference="junk").eye_reference == ""


@pytest.mark.parametrize("name", list(PRESETS))
def test_the_default_settings_are_one_of_the_choices(name):
    assert PRESETS[name][preset_of(Settings(), name)][0] == "Normal"


@pytest.mark.parametrize("name", list(PRESETS))
def test_every_choice_survives_validation(name):
    for i, (_label, values) in enumerate(PRESETS[name]):
        assert preset_of(Settings().copy(**values), name) == i


def test_numbers_from_an_older_version_are_kept_not_overwritten():
    old = app_settings.validate({"smoothing": 62})
    assert old.smoothing == 62 and preset_of(old, "hand_steadiness") is None
