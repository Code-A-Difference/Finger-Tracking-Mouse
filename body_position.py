"""Where the person is in front of the camera, and what that does to the pointer.

Two jobs, both from the same face landmarks head_pose.py and eye_pose.py use:

* tell the person, in plain words, if they've drifted out of a good spot;
* correct eye gaze when they've shifted or leaned since calibrating.

Positions are measured from the middle of the camera picture in *eye gaps*
(the distance between the two eye centres, about 63 mm on an adult). Measured
that way a sideways offset reads the same near or far, and it converts to
millimetres. The camera is assumed to sit at the top centre of the screen.

No camera, Qt or MediaPipe imports, so it's tested with plain numbers.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional, Sequence

RIGHT_EYE_CORNERS = (33, 133)
LEFT_EYE_CORNERS = (263, 362)
EYE_GAP_MM = 63.0
DEFAULT_SCREEN_MM = (344.0, 194.0)      # a 15.6 inch laptop, if the system can't say


@dataclass(frozen=True)
class FacePose:
    x: float        # eye gaps right of the camera's centre line (the person's right)
    y: float        # eye gaps below it
    scale: float    # eye gap as a fraction of the picture's height: bigger = closer


def from_landmarks(landmarks: Sequence[Any], aspect: float, mirrored: bool = True) -> Optional[FacePose]:
    """``aspect`` = frame width / height. ``mirrored`` = the picture was flipped
    selfie-style, so screen right is the person's right."""
    if len(landmarks) <= max(*RIGHT_EYE_CORNERS, *LEFT_EYE_CORNERS):
        return None

    def centre(ids: tuple[int, int]) -> tuple[float, float]:
        a, b = landmarks[ids[0]], landmarks[ids[1]]
        return (a.x + b.x) / 2 * aspect, (a.y + b.y) / 2

    r, l = centre(RIGHT_EYE_CORNERS), centre(LEFT_EYE_CORNERS)
    gap = ((r[0] - l[0]) ** 2 + (r[1] - l[1]) ** 2) ** 0.5
    if gap < 0.02:
        return None
    x = ((r[0] + l[0]) / 2 - aspect / 2) / gap
    y = ((r[1] + l[1]) / 2 - 0.5) / gap
    return FacePose(x if mirrored else -x, y, gap)


def smooth(old: Optional[FacePose], new: FacePose, share: float = 0.2) -> FacePose:
    """Ease towards the new reading, so landmark jitter never reaches the pointer."""
    if old is None:
        return new
    return FacePose(old.x + (new.x - old.x) * share, old.y + (new.y - old.y) * share,
                    old.scale + (new.scale - old.scale) * share)


def check(pose: Optional[FacePose], reference: Optional[FacePose] = None,
          slack: float = 0.17) -> tuple[str, str]:
    """("ok", "") or a code and what to do about it. With a ``reference`` (where
    they sat when calibrating) the advice is how to get back there. ``slack``
    is how far off centre is still fine, as a fraction of the picture's height."""
    if pose is None:
        return "no_face", "Face the camera"
    across, down = pose.x * pose.scale, pose.y * pose.scale       # fractions of picture height
    if reference is None:
        if pose.scale > 0.27:
            return "too_close", "Move back a little"
        if pose.scale < 0.09:
            return "too_far", "Come a little closer"
        ref_across, ref_down = 0.0, -0.03
    else:
        ratio = pose.scale / reference.scale
        if ratio > 1.25:
            return "too_close", "Move back a little"
        if ratio < 0.8:
            return "too_far", "Come a little closer"
        ref_across, ref_down = reference.x * reference.scale, reference.y * reference.scale
    if across - ref_across < -slack:
        return "left", "Move a little to your right"
    if across - ref_across > slack:
        return "right", "Move a little to your left"
    if down - ref_down < -slack:
        return "high", "You're high in the picture: sit lower or tilt the camera up"
    if down - ref_down > slack:
        return "low", "You're low in the picture: sit up or tilt the camera down"
    return "ok", ""


def correct_gaze(point: tuple[float, float], reference: FacePose, pose: FacePose,
                 screen_mm: tuple[float, float] = DEFAULT_SCREEN_MM) -> tuple[float, float]:
    """``point`` is where the calibration says they're looking (0-1 of the
    screen), which assumes they still sit at ``reference``. Return where they're
    really looking from ``pose``, held to the screen. Pass a point that has NOT been
    held to the screen yet, or an edge they can still see becomes unreachable.

    The same eye angle now starts from a different spot (they moved sideways or
    up and down) and covers more or less screen (further or closer). The change
    is capped, so a bad reading can never throw the pointer across the screen.
    """
    kx, ky = EYE_GAP_MM / max(screen_mm[0], 100.0), EYE_GAP_MM / max(screen_mm[1], 80.0)
    distance = max(0.7, min(1.4, reference.scale / pose.scale))     # new distance / old distance
    before = (0.5 + reference.x * kx, reference.y * ky)             # screen point straight ahead of the eyes
    now = (0.5 + pose.x * kx, pose.y * ky)
    out = []
    for axis in (0, 1):
        moved = now[axis] + distance * (point[axis] - before[axis])
        change = max(-0.25, min(0.25, moved - point[axis]))
        out.append(max(0.0, min(1.0, point[axis] + change)))
    return out[0], out[1]


def median(poses: Sequence[FacePose]) -> Optional[FacePose]:
    if not poses:
        return None

    def mid(values: list[float]) -> float:
        values.sort()
        return values[len(values) // 2]

    return FacePose(mid([p.x for p in poses]), mid([p.y for p in poses]), mid([p.scale for p in poses]))


def to_text(pose: Optional[FacePose]) -> str:
    return "" if pose is None else f"{pose.x:.4f},{pose.y:.4f},{pose.scale:.4f}"


def from_text(text: str) -> Optional[FacePose]:
    try:
        x, y, scale = (float(v) for v in text.split(","))
    except (ValueError, AttributeError):
        return None
    if not (-20 <= x <= 20 and -20 <= y <= 20 and 0.02 <= scale <= 1):     # also rejects NaN
        return None
    return FacePose(x, y, scale)
