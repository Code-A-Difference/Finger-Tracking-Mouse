"""Finger Mouse settings: defaults, validation, migration, and storage.

Settings live in one JSON file in the per-user config folder
(``%APPDATA%\\Finger Mouse`` on Windows, ``~/Library/Application Support/Finger
Mouse`` on macOS, ``$XDG_CONFIG_HOME/Finger Mouse`` elsewhere). Every value is
checked on load, so a hand-edited or half-written file can never stop the app
from starting, anything unreadable falls back to its default.

No Qt or camera imports here, so it's usable from tests and the tracking
thread alike.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any

from app_version import APP_NAME
from body_position import from_text as pose_from_text
from gesture_state import GazeCalibration

SETTINGS_VERSION = 2
log = logging.getLogger(__name__)

# Allowed values for the choice settings, first one is the default.
SCREEN_MODES = ("primary", "all")
SCROLL_POSES = ("two_fingers", "index")
HIDE_ACTIONS = ("tray", "minimize", "quit")
RESOLUTIONS = ("auto", "640x480", "800x600", "960x540", "1280x720", "1280x960", "1920x1080")
TRACKING_MODES = ("hand", "eye", "head", "sign")
EYE_CLICK_MODES = ("dwell", "blink", "both")
EYE_CALIBRATION_DETAIL = ("thorough", "quick")
HEAD_POINTER_MODES = ("relative", "absolute")
HEAD_CLICK_MODES = ("wink", "blink")
HEAD_MOUTH_ACTIONS = ("drag", "scroll", "click", "off")
HEAD_SMILE_ACTIONS = ("off", "pause", "double_click", "right_click")
TEXT_SIZES = ("normal", "large", "largest")
HALO_COLORS = ("auto", "yellow", "blue", "pink")
MINI_SIZES = ("normal", "small", "large")
MINI_CORNERS = ("bottom_right", "bottom_left", "top_right", "top_left")


@dataclass
class Settings:
    # ---- tracking mode --------------------------------------------------
    tracking_mode: str = "hand"      # "hand" (pinch/drag/scroll), "eye" (gaze pointer) or "head" (nose pointer, wink clicks)

    # ---- camera -------------------------------------------------------
    camera: str = "auto"            # "auto", "cv:<index>" or "url" (uses stream_url)
    camera_resolution: str = "auto"  # one of RESOLUTIONS; the driver has the final say
    camera_zoom: float = -1.0        # -1 = leave the driver's zoom alone
    stream_url: str = ""             # phone / network camera stream (experimental)
    mirror: bool = True              # selfie view: move right, pointer goes right

    # ---- pointer ------------------------------------------------------
    screen: str = "primary"          # which area the hand maps onto
    reach: int = 80                  # % of the camera frame that spans the whole screen
    smoothing: int = 50              # 0 = raw and twitchy, 100 = very steady but laggy
    halo_size: int = 36              # px, the on-screen tracking ring
    show_halo: bool = True
    pause_on_physical_mouse: bool = True

    halo_color: str = "auto"         # "auto" changes with what the hand, head or eyes are doing

    # ---- the camera in the corner -------------------------------------
    show_mini_window: bool = True    # small camera window on top of other apps while tracking
    mini_size: str = "normal"
    mini_corner: str = "bottom_right"
    mini_screen: str = ""            # name of the screen it was dragged to; "" = the main one

    # ---- seeing and hearing -------------------------------------------
    text_size: str = "normal"
    high_contrast: bool = False
    sounds: bool = False             # a soft sound on a click, and when the person is lost or found

    start_at_login: bool = False     # open and start tracking when the computer starts (start_at_login.py)

    # ---- click & drag -------------------------------------------------
    click_enabled: bool = True
    pinch_threshold: int = 30        # thumb–index gap, % of hand size, that counts as a pinch
    pinch_release_gap: int = 14      # how much further apart they must open to release
    click_stability: int = 2         # frames the pinch must hold before it counts
    drag_enabled: bool = True
    pinch_hold_ms: int = 420         # hold a pinch this long to press-and-hold (drag)

    # ---- scrolling ----------------------------------------------------
    scroll_enabled: bool = True
    scroll_pose: str = "two_fingers"
    scroll_sensitivity: int = 35
    scroll_dead_zone: int = 25       # % of hand size to move before scrolling starts
    scroll_reverse: bool = False

    # ---- eye tracking ---------------------------------------------------
    eye_smoothing: int = 65          # like `smoothing`, but gaze needs steadier defaults, it's noisier
    eye_click_mode: str = "dwell"    # "dwell" (look and hold), "blink" or "both"
    eye_dwell_ms: int = 700          # how long a steady gaze takes to click
    eye_dwell_radius: int = 4        # % of screen width the gaze may drift and still count as "steady"
    eye_blink_ms: int = 250          # how long an eye must stay shut to count as a deliberate blink
    eye_calibration: str = ""        # GazeCalibration.to_json(); "" = not calibrated yet
    eye_calibration_detail: str = "thorough"   # "thorough": 25 points + a moving dot + a check (~70 s); "quick": 13 points

    eye_reference: str = ""          # where they sat when calibrating (body_position.to_text); "" = unknown

    # ---- head pointer (tracking_mode "head") ---------------------------
    head_pointer_mode: str = "relative"   # "relative" (like a mouse) or "absolute" (nose points at the spot)
    head_speed: int = 45             # how far a head movement moves the pointer
    head_acceleration: int = 50      # how much more a quick movement goes than a slow one (relative)
    head_dead_zone: int = 20         # movement slower than this is ignored (tremor, breathing)
    head_smoothing: int = 50
    head_reach: int = 35             # absolute: how far to turn (% of face width) to reach an edge
    head_click: str = "wink"         # "wink" (left eye = left click, right eye = right click) or "blink" (long blink = click)
    head_wink_ms: int = 200          # how long a wink must be held to click
    head_swap_winks: bool = False    # for cameras that hand over an un-mirrored picture
    head_mouth_action: str = "drag"  # mouth open: "drag", "scroll" (nod to scroll), "click", "off"
    head_smile_action: str = "off"   # held smile: "off", "pause" (toggle), "double_click", "right_click"

    # ---- snap (eye and head modes) ---------------------------------------
    snap_enabled: bool = False       # lock the pointer still once it settles; it lets go on a deliberate move
    snap_strength: int = 3           # how far (% of the screen) it can be pulled before it lets go

    # ---- sign-language typing (tracking_mode "sign") --------------------
    sign_hold_ms: int = 600          # how long to hold a sign before it types
    sign_confidence: int = 20        # %, how clearly it must match one taught sign over the next best
    sign_capitals: bool = False      # type letters as capitals

    # ---- optional hide gesture ----------------------------------------
    hide_gesture_enabled: bool = False
    hide_gesture_confirmed: bool = False  # the user has read and accepted the warning
    hide_gesture_action: str = "tray"
    hide_gesture_hold_ms: int = 1200

    # ---- caregiver lock ---------------------------------------------------
    caregiver_lock: bool = False     # only Home shows; setup opens with a 3-second hold or the PIN
    caregiver_pin: str = ""          # "salt$sha256(salt+pin)", "" = no PIN (hold to open)

    # ---- debugging ----------------------------------------------------
    show_landmarks: bool = True
    show_gesture_state: bool = True
    show_diagnostics: bool = False
    verbose_logging: bool = False

    # ---- updates (updates.py) --------------------------------------------
    check_for_updates: bool = True   # ask GitHub at start-up whether a newer version is out
    skipped_update: str = ""         # a version the user chose to skip ("2.8.0")

    version: int = SETTINGS_VERSION

    # ------------------------------------------------------------------
    @property
    def release_threshold(self) -> int:
        return self.pinch_threshold + self.pinch_release_gap

    def copy(self, **changes: Any) -> "Settings":
        data = asdict(self)
        data.update(changes)
        return validate(data)


# (minimum, maximum) for every integer / float setting.
_RANGES: dict[str, tuple[float, float]] = {
    "camera_zoom": (-1.0, 1000.0),
    "reach": (50, 100),
    "smoothing": (0, 100),
    "halo_size": (16, 80),
    "pinch_threshold": (10, 60),
    "pinch_release_gap": (5, 40),
    "click_stability": (1, 5),
    "pinch_hold_ms": (150, 1500),
    "scroll_sensitivity": (5, 100),
    "scroll_dead_zone": (5, 60),
    "hide_gesture_hold_ms": (600, 3000),
    "eye_smoothing": (0, 100),
    "eye_dwell_ms": (300, 2500),
    "eye_dwell_radius": (1, 15),
    "eye_blink_ms": (100, 800),
    "head_speed": (1, 100),
    "head_acceleration": (0, 100),
    "head_dead_zone": (0, 100),
    "head_smoothing": (0, 100),
    "head_reach": (10, 80),
    "head_wink_ms": (100, 600),
    "snap_strength": (1, 10),
    "sign_hold_ms": (250, 1500),
    "sign_confidence": (5, 60),
}
_CHOICES: dict[str, tuple[str, ...]] = {
    "screen": SCREEN_MODES,
    "scroll_pose": SCROLL_POSES,
    "hide_gesture_action": HIDE_ACTIONS,
    "camera_resolution": RESOLUTIONS,
    "tracking_mode": TRACKING_MODES,
    "eye_click_mode": EYE_CLICK_MODES,
    "eye_calibration_detail": EYE_CALIBRATION_DETAIL,
    "head_pointer_mode": HEAD_POINTER_MODES,
    "head_click": HEAD_CLICK_MODES,
    "head_mouth_action": HEAD_MOUTH_ACTIONS,
    "head_smile_action": HEAD_SMILE_ACTIONS,
    "text_size": TEXT_SIZES,
    "halo_color": HALO_COLORS,
    "mini_size": MINI_SIZES,
    "mini_corner": MINI_CORNERS,
}


# The window offers a few plain choices instead of a slider for every number.
# Each choice sets one or more settings; "Normal" is always the default.
PRESETS: dict[str, tuple[tuple[str, dict[str, int]], ...]] = {
    "halo_size": (("Small", {"halo_size": 24}),
                  ("Normal", {"halo_size": 36}),
                  ("Large", {"halo_size": 56}),
                  ("Largest", {"halo_size": 80})),
    "head_speed": (("Slow", {"head_speed": 30, "head_acceleration": 35}),
                   ("Normal", {"head_speed": 45, "head_acceleration": 50}),
                   ("Fast", {"head_speed": 65, "head_acceleration": 65})),
    "head_steadiness": (("Quick", {"head_dead_zone": 10, "head_smoothing": 30}),
                        ("Normal", {"head_dead_zone": 20, "head_smoothing": 50}),
                        ("Extra steady", {"head_dead_zone": 35, "head_smoothing": 70})),
    "hand_reach": (("Small", {"reach": 65}),
                   ("Normal", {"reach": 80}),
                   ("Large", {"reach": 95})),
    "hand_steadiness": (("Quick", {"smoothing": 30}),
                        ("Normal", {"smoothing": 50}),
                        ("Extra steady", {"smoothing": 75})),
    "pinch": (("Easy", {"pinch_threshold": 38, "pinch_release_gap": 14, "click_stability": 1}),
              ("Normal", {"pinch_threshold": 30, "pinch_release_gap": 14, "click_stability": 2}),
              ("Firm", {"pinch_threshold": 24, "pinch_release_gap": 16, "click_stability": 3})),
    "drag_hold": (("Short", {"pinch_hold_ms": 300}),
                  ("Normal", {"pinch_hold_ms": 420}),
                  ("Long", {"pinch_hold_ms": 800})),
    "wink_hold": (("Quick", {"head_wink_ms": 130}),
                  ("Normal", {"head_wink_ms": 200}),
                  ("Long", {"head_wink_ms": 350})),
    "scroll_speed": (("Slow", {"scroll_sensitivity": 20}),
                     ("Normal", {"scroll_sensitivity": 35}),
                     ("Fast", {"scroll_sensitivity": 60})),
    "eye_click_speed": (("Quick", {"eye_dwell_ms": 500, "eye_blink_ms": 200}),
                        ("Normal", {"eye_dwell_ms": 700, "eye_blink_ms": 250}),
                        ("Patient", {"eye_dwell_ms": 1100, "eye_blink_ms": 350})),
    "eye_steadiness": (("Quick", {"eye_smoothing": 50, "eye_dwell_radius": 3}),
                       ("Normal", {"eye_smoothing": 65, "eye_dwell_radius": 4}),
                       ("Extra steady", {"eye_smoothing": 80, "eye_dwell_radius": 6})),
    "sign_speed": (("Careful", {"sign_hold_ms": 900, "sign_confidence": 30}),
                   ("Normal", {"sign_hold_ms": 600, "sign_confidence": 20}),
                   ("Fast", {"sign_hold_ms": 400, "sign_confidence": 15})),
}


def preset_of(settings: "Settings", name: str) -> int | None:
    """Which choice the settings match, or None for numbers set in an older version."""
    for i, (_label, values) in enumerate(PRESETS[name]):
        if all(getattr(settings, key) == value for key, value in values.items()):
            return i
    return None


def validate(data: dict[str, Any]) -> Settings:
    """Build a Settings from untrusted data: clamp numbers, reject bad choices."""
    defaults = Settings()
    clean: dict[str, Any] = {}
    for f in fields(Settings):
        name = f.name
        fallback = getattr(defaults, name)
        value = data.get(name, fallback)
        if isinstance(fallback, bool):
            clean[name] = value if isinstance(value, bool) else fallback
        elif isinstance(fallback, (int, float)):
            lo, hi = _RANGES.get(name, (-(2**31), 2**31))
            try:
                number = float(value)
                if number != number:  # NaN
                    raise ValueError
                number = max(lo, min(hi, number))
                clean[name] = int(round(number)) if isinstance(fallback, int) else number
            except (TypeError, ValueError, OverflowError):
                clean[name] = fallback
        elif name in _CHOICES:
            clean[name] = value if value in _CHOICES[name] else fallback
        else:
            clean[name] = value if isinstance(value, str) else fallback

    cam = clean["camera"]
    if not (cam in ("auto", "url") or (cam.startswith("cv:") and cam[3:].isdigit())):
        clean["camera"] = "auto"
    clean["stream_url"] = clean["stream_url"].strip()[:500]
    if not GazeCalibration.from_json(clean["eye_calibration"]).is_calibrated:
        clean["eye_calibration"] = ""
    clean["eye_calibration"] = clean["eye_calibration"][:8000]
    if pose_from_text(clean["eye_reference"]) is None:
        clean["eye_reference"] = ""
    pin = clean["caregiver_pin"]
    if pin and not (len(pin) <= 200 and pin.count("$") == 1 and len(pin.split("$")[1]) == 64):
        clean["caregiver_pin"] = ""
    # The hide gesture only runs once its warning has been accepted.
    if not clean["hide_gesture_confirmed"]:
        clean["hide_gesture_enabled"] = False
    clean["version"] = SETTINGS_VERSION
    return Settings(**clean)


def migrate(data: dict[str, Any]) -> dict[str, Any]:
    """Carry settings from Finger Mouse 2.1 and earlier into the new names."""
    try:
        version = int(data.get("version", 1) or 1)
    except (TypeError, ValueError, OverflowError):
        version = SETTINGS_VERSION          # damaged, not old: validate() sorts the rest out
    if version >= SETTINGS_VERSION:
        return data
    out = dict(data)
    if "camera" in data and not isinstance(data["camera"], str):
        try:
            index = int(data["camera"])
            out["camera"] = "auto" if index < 0 else f"cv:{index}"
        except (TypeError, ValueError):
            out["camera"] = "auto"
    view = data.get("camera_view")
    if view == "wide":
        out.setdefault("camera_resolution", "1280x720")
    elif view == "standard":
        out.setdefault("camera_resolution", "640x480")
    if "response" in data:
        # "response" was the share of each new position used (5–50%): high =
        # snappy. Smoothing runs the other way.
        try:
            response = max(5, min(50, int(data["response"])))
            out.setdefault("smoothing", round(100 - (response - 5) * 100 / 45))
        except (TypeError, ValueError):
            pass
    renames = {
        "pinch_distance": "pinch_threshold",
        "cursor_size": "halo_size",
    }
    for old, new in renames.items():
        if old in data:
            out.setdefault(new, data[old])
    if data.get("flip_off_enabled") is True:
        # They already accepted the old confirmation dialog to turn it on.
        out.setdefault("hide_gesture_enabled", True)
        out.setdefault("hide_gesture_confirmed", True)
    return out


def hash_pin(pin: str, salt: str | None = None) -> str:
    """The caregiver PIN as stored: never the digits themselves."""
    import hashlib
    import secrets
    salt = salt or secrets.token_hex(8)
    return f"{salt}${hashlib.sha256((salt + pin).encode('utf-8')).hexdigest()}"


def pin_matches(stored: str, pin: str) -> bool:
    import hmac
    if not stored or "$" not in stored:
        return False
    salt = stored.split("$", 1)[0]
    return hmac.compare_digest(hash_pin(pin, salt), stored)


def config_dir() -> Path:
    """Per-user folder for settings and logs; never inside the app bundle."""
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / APP_NAME


def signs_path() -> Path:
    """Your taught fingerspelling signs (sign_language.SignBook), kept apart from
    settings.json: they're much bigger, and Restore defaults must not wipe them."""
    return config_dir() / "signs.json"


def load_signs_text() -> str:
    try:
        return signs_path().read_text(encoding="utf-8")
    except (OSError, ValueError):           # missing, locked or damaged
        return ""


def save_signs_text(text: str) -> None:
    path = signs_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def settings_path() -> Path:
    return config_dir() / "settings.json"


def load(path: Path | None = None) -> Settings:
    path = path or settings_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("settings file is not an object")
    except FileNotFoundError:
        return Settings()
    except (OSError, ValueError) as exc:
        log.warning("Settings unreadable (%s); using defaults", exc)
        try:                                # keep what was there: it may hold a calibration worth rescuing
            os.replace(path, path.with_name(path.name + ".damaged"))
        except OSError:
            pass
        return Settings()
    return validate(migrate(raw))


def save(settings: Settings, path: Path | None = None) -> bool:
    """Write atomically (temp file + rename) so a crash can't leave half a file."""
    path = path or settings_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(json.dumps(asdict(settings), indent=2), encoding="utf-8")
        os.replace(temporary, path)
        return True
    except OSError as exc:
        # Settings are a convenience; failing to save must never stop the mouse.
        log.warning("Could not save settings: %s", exc)
        return False
