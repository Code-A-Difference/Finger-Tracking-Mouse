"""Moving, clicking and scrolling the real system pointer.

Two layers:

* **Backends** talk to the operating system's own input APIs, SendInput on
  Windows, Quartz events on macOS, and PyAutoGUI/XTest on Linux (X11).
  Native calls matter for dragging: macOS only treats a held button plus
  movement as a drag if the movement arrives as "dragged" events, which a
  plain cursor warp is not.
* **PointerOutput** is a small thread that owns the backend. The tracking
  thread hands it commands (move, click, press, release, scroll) and never
  waits; commands run in order, and a burst of moves collapses into the
  latest one so the pointer never lags behind a backlog. Because it's its own
  thread, a busy window or a slow camera can't hold up the pointer, and it is
  the one place that guarantees the button is released on stop, error or
  exit.

Coordinates are native desktop coordinates for each OS (physical pixels on
Windows, points on macOS, X11 pixels on Linux).
"""

from __future__ import annotations

import atexit
import collections
import logging
import math
import sys
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

log = logging.getLogger(__name__)

Rect = tuple[int, int, int, int]  # left, top, width, height


class PointerBackend:
    """What every backend provides. Methods may raise; PointerOutput copes."""

    name = "none"

    def desktop_rect(self, mode: str) -> Rect:
        raise NotImplementedError

    def position(self) -> Optional[tuple[int, int]]:
        return None

    def move(self, x: int, y: int, button_down: bool) -> None:
        raise NotImplementedError

    def button(self, down: bool, x: int, y: int, click_count: int = 1) -> None:
        raise NotImplementedError

    def click(self, x: int, y: int) -> None:
        self.move(x, y, False)
        self.button(True, x, y)
        self.button(False, x, y)

    def right_click(self, x: int, y: int) -> None:
        raise NotImplementedError

    def type_text(self, text: str) -> None:
        """Type ``text`` into whatever has keyboard focus (sign-language typing)."""
        raise NotImplementedError

    def key(self, name: str) -> None:
        """Press and release one key: "backspace" or "enter"."""
        raise NotImplementedError

    def wheel(self, notches: float) -> float:
        """Scroll by up to ``notches``; return how much was actually sent.
        Backends that only do whole steps send what they can and the rest
        carries over to the next call."""
        raise NotImplementedError


# ---------------------------------------------------------------------------
# Windows
# ---------------------------------------------------------------------------

class WindowsBackend(PointerBackend):
    """SendInput: the same path a real mouse driver's input takes."""

    name = "windows-sendinput"
    INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
    KEYUP, UNICODE = 0x0002, 0x0004
    VK = {"backspace": 0x08, "enter": 0x0D}
    MOVE, LEFTDOWN, LEFTUP, WHEEL = 0x0001, 0x0002, 0x0004, 0x0800
    RIGHTDOWN, RIGHTUP = 0x0008, 0x0010
    VIRTUALDESK, ABSOLUTE = 0x4000, 0x8000
    WHEEL_DELTA = 120
    WHEEL_STEP = 30   # send quarter-notches: smooth, and every app understands it
    MARKER = 0x464D   # "FM" in dwExtraInfo, so our own input is recognisable

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        self._ct = ctypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._user32 = user32

        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                        ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

        class _INPUTUNION(ctypes.Union):
            # KEYBDINPUT/HARDWAREINPUT are smaller than MOUSEINPUT on every
            # architecture, so this union has the size SendInput expects.
            _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]

        class INPUT(ctypes.Structure):
            _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]

        self._MOUSEINPUT, self._KEYBDINPUT, self._INPUT = MOUSEINPUT, KEYBDINPUT, INPUT
        user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
        user32.SendInput.restype = wintypes.UINT
        user32.GetSystemMetrics.argtypes = (ctypes.c_int,)
        user32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
        self._point = wintypes.POINT
        # Physical pixels, not scaled ones. Qt normally sets this already; if
        # so the call fails harmlessly.
        try:
            user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
        except (AttributeError, OSError):
            pass
        self._wheel_carry = 0.0

    def desktop_rect(self, mode: str) -> Rect:
        m = self._user32.GetSystemMetrics
        if mode == "all":
            return (m(76), m(77), m(78), m(79))   # SM_[XY]VIRTUALSCREEN, SM_C[XY]VIRTUALSCREEN
        return (0, 0, m(0), m(1))                  # primary monitor: SM_C[XY]SCREEN

    def position(self) -> Optional[tuple[int, int]]:
        p = self._point()
        if self._user32.GetCursorPos(self._ct.byref(p)):
            return (p.x, p.y)
        return None

    def _absolute(self, x: int, y: int) -> tuple[int, int]:
        # SendInput's absolute units are 0–65535 across the virtual desktop,
        # and a unit u lands on pixel floor(u * width / 65536). The ceiling
        # below is the smallest u that lands exactly on pixel x.
        left, top, width, height = self.desktop_rect("all")
        ux = math.ceil((x - left) * 65536 / max(width, 1))
        uy = math.ceil((y - top) * 65536 / max(height, 1))
        return max(0, min(65535, ux)), max(0, min(65535, uy))

    def _mouse(self, flags: int, x: int = 0, y: int = 0, data: int = 0):
        inp = self._INPUT(type=self.INPUT_MOUSE)
        inp.u.mi = self._MOUSEINPUT(x, y, data & 0xFFFFFFFF, flags, 0, self.MARKER)
        return inp

    def _send(self, *inputs) -> None:
        array = (self._INPUT * len(inputs))(*inputs)
        sent = self._user32.SendInput(len(inputs), array, self._ct.sizeof(self._INPUT))
        if sent != len(inputs):
            err = self._ct.get_last_error()
            # 5 = access denied: the pointer is over a window running as
            # administrator (UIPI). Windows won't let normal apps send it input.
            raise OSError(err, "Windows blocked mouse input" + (
                " (a window running as administrator is in front)" if err == 5 else ""))

    def _move_input(self, x: int, y: int):
        ax, ay = self._absolute(x, y)
        return self._mouse(self.MOVE | self.ABSOLUTE | self.VIRTUALDESK, ax, ay)

    def move(self, x: int, y: int, button_down: bool) -> None:
        self._send(self._move_input(x, y))

    def button(self, down: bool, x: int, y: int, click_count: int = 1) -> None:
        # Move and press in one SendInput call so nothing can land in between.
        self._send(self._move_input(x, y), self._mouse(self.LEFTDOWN if down else self.LEFTUP))

    def click(self, x: int, y: int) -> None:
        self._send(self._move_input(x, y), self._mouse(self.LEFTDOWN), self._mouse(self.LEFTUP))

    def right_click(self, x: int, y: int) -> None:
        self._send(self._move_input(x, y), self._mouse(self.RIGHTDOWN), self._mouse(self.RIGHTUP))

    def _key_input(self, vk: int = 0, scan: int = 0, flags: int = 0):
        inp = self._INPUT(type=self.INPUT_KEYBOARD)
        inp.u.ki = self._KEYBDINPUT(vk, scan, flags, 0, self.MARKER)
        return inp

    def type_text(self, text: str) -> None:
        # KEYEVENTF_UNICODE types the character itself, whatever the keyboard layout.
        inputs = []
        units = text.encode("utf-16-le")
        for i in range(0, len(units), 2):
            code = int.from_bytes(units[i:i + 2], "little")
            inputs += [self._key_input(scan=code, flags=self.UNICODE),
                       self._key_input(scan=code, flags=self.UNICODE | self.KEYUP)]
        if inputs:
            self._send(*inputs)

    def key(self, name: str) -> None:
        vk = self.VK[name]
        self._send(self._key_input(vk=vk), self._key_input(vk=vk, flags=self.KEYUP))

    def wheel(self, notches: float) -> float:
        self._wheel_carry += notches * self.WHEEL_DELTA
        steps = int(self._wheel_carry / self.WHEEL_STEP)
        if not steps:
            return 0.0
        delta = steps * self.WHEEL_STEP
        self._wheel_carry -= delta
        self._send(self._mouse(self.WHEEL, data=delta))
        return delta / self.WHEEL_DELTA


# ---------------------------------------------------------------------------
# macOS
# ---------------------------------------------------------------------------

class MacBackend(PointerBackend):
    """Quartz event services. Needs the Accessibility permission."""

    name = "macos-quartz"
    PIXELS_PER_NOTCH = 40
    DOUBLE_CLICK_SECONDS = 0.5
    DOUBLE_CLICK_DISTANCE = 6

    def __init__(self) -> None:
        import Quartz  # pyobjc-framework-Quartz

        self.Q = Quartz
        self._wheel_carry = 0.0
        self._last_click = (0.0, 0, 0)
        self._click_count = 0
        try:
            from AppKit import NSEvent  # pyobjc-framework-Cocoa
            self.DOUBLE_CLICK_SECONDS = float(NSEvent.doubleClickInterval())
        except Exception:
            pass

    def desktop_rect(self, mode: str) -> Rect:
        Q = self.Q
        if mode == "all":
            err, ids, count = Q.CGGetActiveDisplayList(16, None, None)
            if not err and count:
                rects = [Q.CGDisplayBounds(i) for i in ids[:count]]
                left = min(r.origin.x for r in rects)
                top = min(r.origin.y for r in rects)
                right = max(r.origin.x + r.size.width for r in rects)
                bottom = max(r.origin.y + r.size.height for r in rects)
                return (int(left), int(top), int(right - left), int(bottom - top))
        r = Q.CGDisplayBounds(Q.CGMainDisplayID())
        return (int(r.origin.x), int(r.origin.y), int(r.size.width), int(r.size.height))

    def position(self) -> Optional[tuple[int, int]]:
        loc = self.Q.CGEventGetLocation(self.Q.CGEventCreate(None))
        return (int(loc.x), int(loc.y))

    def _post(self, kind: int, x: int, y: int, click_count: int = 0, button: Optional[int] = None) -> None:
        Q = self.Q
        event = Q.CGEventCreateMouseEvent(None, kind, (x, y), Q.kCGMouseButtonLeft if button is None else button)
        if event is None:
            raise OSError("macOS refused to create a mouse event (check Accessibility permission)")
        if click_count:
            Q.CGEventSetIntegerValueField(event, Q.kCGMouseEventClickState, click_count)
        Q.CGEventPost(Q.kCGHIDEventTap, event)

    def move(self, x: int, y: int, button_down: bool) -> None:
        Q = self.Q
        self._post(Q.kCGEventLeftMouseDragged if button_down else Q.kCGEventMouseMoved, x, y)

    def _count_for(self, x: int, y: int) -> int:
        # macOS apps recognise a double-click from the click-state field, so
        # two quick pinches in one spot must say "2", not "1" twice.
        t, lx, ly = self._last_click
        now = time.monotonic()
        near = abs(x - lx) <= self.DOUBLE_CLICK_DISTANCE and abs(y - ly) <= self.DOUBLE_CLICK_DISTANCE
        self._click_count = self._click_count + 1 if (now - t <= self.DOUBLE_CLICK_SECONDS and near) else 1
        self._last_click = (now, x, y)
        return self._click_count

    def button(self, down: bool, x: int, y: int, click_count: int = 1) -> None:
        Q = self.Q
        count = self._count_for(x, y) if down else max(1, self._click_count)
        self._post(Q.kCGEventLeftMouseDown if down else Q.kCGEventLeftMouseUp, x, y, count)

    def type_text(self, text: str) -> None:
        Q = self.Q
        for ch in text:
            for down in (True, False):
                event = Q.CGEventCreateKeyboardEvent(None, 0, down)
                Q.CGEventKeyboardSetUnicodeString(event, len(ch.encode("utf-16-le")) // 2, ch)
                Q.CGEventPost(Q.kCGHIDEventTap, event)

    def key(self, name: str) -> None:
        Q = self.Q
        code = {"backspace": 51, "enter": 36}[name]
        for down in (True, False):
            Q.CGEventPost(Q.kCGHIDEventTap, Q.CGEventCreateKeyboardEvent(None, code, down))

    def right_click(self, x: int, y: int) -> None:
        Q = self.Q
        self._post(Q.kCGEventMouseMoved, x, y)
        self._post(Q.kCGEventRightMouseDown, x, y, 1, Q.kCGMouseButtonRight)
        self._post(Q.kCGEventRightMouseUp, x, y, 1, Q.kCGMouseButtonRight)

    def wheel(self, notches: float) -> float:
        Q = self.Q
        self._wheel_carry += notches * self.PIXELS_PER_NOTCH
        pixels = int(self._wheel_carry)
        if not pixels:
            return 0.0
        self._wheel_carry -= pixels
        event = Q.CGEventCreateScrollWheelEvent(None, Q.kCGScrollEventUnitPixel, 1, pixels)
        Q.CGEventPost(Q.kCGHIDEventTap, event)
        return pixels / self.PIXELS_PER_NOTCH


# ---------------------------------------------------------------------------
# Linux (X11) and anything else
# ---------------------------------------------------------------------------

class PyAutoGUIBackend(PointerBackend):
    """PyAutoGUI, XTest on Linux. Wayland sessions generally refuse this."""

    name = "pyautogui"

    def __init__(self) -> None:
        # PyAutoGUI imports MouseInfo, which on Linux calls sys.exit() if
        # tkinter is missing, and the app bundle has no tkinter. Finger Mouse
        # never uses MouseInfo, so a stand-in keeps that import harmless.
        if "mouseinfo" not in sys.modules:
            import types

            stub = types.ModuleType("mouseinfo")
            stub.mouseInfo = lambda *args, **kwargs: None  # type: ignore[attr-defined]
            sys.modules["mouseinfo"] = stub
        import pyautogui

        pyautogui.FAILSAFE = False   # our own safety: physical-mouse override + Esc/Stop
        pyautogui.PAUSE = 0
        self.p = pyautogui
        self._wheel_carry = 0.0

    def desktop_rect(self, mode: str) -> Rect:
        w, h = self.p.size()
        return (0, 0, int(w), int(h))

    def position(self) -> Optional[tuple[int, int]]:
        pos = self.p.position()
        return (int(pos.x), int(pos.y))

    def move(self, x: int, y: int, button_down: bool) -> None:
        self.p.moveTo(x, y, _pause=False)

    def button(self, down: bool, x: int, y: int, click_count: int = 1) -> None:
        (self.p.mouseDown if down else self.p.mouseUp)(x=x, y=y, button="left", _pause=False)

    def right_click(self, x: int, y: int) -> None:
        self.p.click(x=x, y=y, button="right", _pause=False)

    def type_text(self, text: str) -> None:
        self.p.write(text, _pause=False)

    def key(self, name: str) -> None:
        self.p.press(name, _pause=False)

    def wheel(self, notches: float) -> float:
        self._wheel_carry += notches
        clicks = int(self._wheel_carry)
        if not clicks:
            return 0.0
        self._wheel_carry -= clicks
        self.p.scroll(clicks, _pause=False)
        return float(clicks)


def create_backend() -> PointerBackend:
    """The best backend for this OS, falling back to PyAutoGUI."""
    try:
        if sys.platform == "win32":
            return WindowsBackend()
        if sys.platform == "darwin":
            return MacBackend()
    except Exception:
        log.exception("Native pointer backend unavailable; using PyAutoGUI")
    return PyAutoGUIBackend()


# ---------------------------------------------------------------------------
# The output thread
# ---------------------------------------------------------------------------

@dataclass
class _Command:
    kind: str                # move, click, right_click, press, release, scroll, type, key, release_all
    x: int = 0
    y: int = 0
    amount: float = 0.0
    text: str = ""


class PointerOutput(threading.Thread):
    """Performs pointer commands in order on its own thread.

    ``on_event(kind, message)`` is called (from this thread) for things the
    UI should know: "error" (one command failed, e.g. Windows refusing input
    to an administrator window), "refused" (the desktop ignores us entirely:
    no Accessibility permission on macOS, or a Wayland session on Linux),
    "override" (the user moved the real mouse), "resumed", and "released" (a
    held button was let go by cleanup).
    """

    OVERRIDE_DISTANCE = 40     # px someone must push the real pointer to count as taking over
    OVERRIDE_PAUSE = 1.5       # s hand control stays paused after they stop moving it
    OVERRIDE_WITHIN = 0.6      # s: pushes closer together than this add up

    def __init__(self, backend: PointerBackend, on_event: Optional[Callable[[str, str], None]] = None,
                 pause_on_physical_mouse: bool = True) -> None:
        super().__init__(name="pointer-output", daemon=True)
        self.backend = backend
        self.on_event = on_event or (lambda kind, message: None)
        self.pause_on_physical_mouse = pause_on_physical_mouse
        self._queue: collections.deque[_Command] = collections.deque()
        self._cond = threading.Condition()
        self._halt = False
        self._button_down = False
        self._last_set: Optional[tuple[int, int]] = None
        self._paused_until = 0.0
        self.adds_up = True        # several small pushes count as one (off when the target may be off-screen)
        self._pushed = 0.0
        self._pushed_at = 0.0
        self._seen_at: Optional[tuple[int, int]] = None    # the real pointer, while paused
        self._release_owed = False     # the system refused to let go of the button: keep trying
        self.last_command_at = time.monotonic()
        self.busy_since: Optional[float] = None   # for the freeze watchdog
        self.errors = 0
        self._verified = False     # has the pointer been seen to go where we sent it?
        self._verify_misses = 0
        atexit.register(self._atexit_release)

    # -- called from any thread ---------------------------------------------
    @property
    def button_down(self) -> bool:
        return self._button_down

    @property
    def paused(self) -> bool:
        return time.monotonic() < self._paused_until

    def queue_depth(self) -> int:
        return len(self._queue)

    def move(self, x: int, y: int) -> None:
        self._put(_Command("move", x, y), coalesce=True)

    def click(self, x: int, y: int) -> None:
        self._put(_Command("click", x, y))

    def right_click(self, x: int, y: int) -> None:
        self._put(_Command("right_click", x, y))

    def type_text(self, text: str) -> None:
        if text:
            self._put(_Command("type", text=text))

    def key(self, name: str) -> None:
        self._put(_Command("key", text=name))

    def press(self, x: int, y: int) -> None:
        self._put(_Command("press", x, y))

    def release(self) -> None:
        self._put(_Command("release"))

    def scroll(self, notches: float) -> None:
        if notches:
            self._put(_Command("scroll", amount=notches))

    def release_all(self) -> None:
        """Drop anything queued and make sure the button is up."""
        with self._cond:
            self._queue.clear()
            self._queue.append(_Command("release_all"))
            self._cond.notify()

    def stop(self, timeout: float = 2.0) -> None:
        self.release_all()
        with self._cond:
            self._halt = True
            self._cond.notify()
        if self.is_alive():
            self.join(timeout)
        self._atexit_release()

    # -- internals ----------------------------------------------------------
    def _put(self, command: _Command, coalesce: bool = False) -> None:
        with self._cond:
            if coalesce and self._queue and self._queue[-1].kind == "move":
                self._queue[-1] = command   # only the newest position matters
            else:
                self._queue.append(command)
            self._cond.notify()

    def run(self) -> None:
        while True:
            with self._cond:
                if not self._queue and not self._halt:
                    self._cond.wait(0.1 if self.paused or self._release_owed else 0.5)
                if self._halt and not self._queue:
                    break
                command = self._queue.popleft() if self._queue else None
            if self._release_owed:
                self._force_release()
            if self.paused:
                self._extend_pause()
            if command is None:
                continue
            self.busy_since = time.monotonic()
            try:
                self._perform(command)
            except Exception as exc:
                self.errors += 1
                log.exception("Pointer command %s failed", command.kind)
                self.on_event("error", str(exc))
                # Whatever failed, don't leave the button held.
                self._force_release()
            finally:
                self.busy_since = None
                self.last_command_at = time.monotonic()
        for _ in range(10):            # closing with the button held is the one thing that must not happen
            self._force_release()
            if not self._button_down:
                break
            time.sleep(0.1)

    def _extend_pause(self) -> None:
        """They're still moving the mouse: the pause runs from when they stop."""
        try:
            pos = self.backend.position()
        except Exception:
            return
        if pos is not None and self._seen_at is not None and pos != self._seen_at:
            self._paused_until = time.monotonic() + self.OVERRIDE_PAUSE
        self._seen_at = pos

    def _user_moved_mouse(self) -> bool:
        """True if the real pointer isn't where we last put it: someone is
        using a physical mouse or trackpad, so hand control steps aside."""
        if not self.pause_on_physical_mouse or self._last_set is None:
            return False
        try:
            pos = self.backend.position()
        except Exception:
            return False
        if pos is None:
            return False
        off = max(abs(pos[0] - self._last_set[0]), abs(pos[1] - self._last_set[1]))
        now = time.monotonic()
        if now - self._pushed_at > self.OVERRIDE_WITHIN:
            self._pushed = 0.0
        if off > 2 and self.adds_up:      # a pixel or two is only rounding
            # each command puts the pointer back, so a slow push only ever shows a little at a time
            self._pushed += off
            self._pushed_at = now
        if max(off, self._pushed) <= self.OVERRIDE_DISTANCE:
            return False
        self._pushed = 0.0
        self._seen_at = pos
        return True

    def _perform(self, c: _Command) -> None:
        b = self.backend
        if c.kind == "release_all":
            self._force_release()
            return
        if c.kind == "release":
            if self._button_down:
                pos = self._last_set or (b.position() or (0, 0))
                b.button(False, *pos)
                self._button_down = self._release_owed = False
            return

        now = time.monotonic()
        if self._user_moved_mouse():
            was_paused = self.paused
            self._force_release()          # helping someone mid-drag: drop it and step aside
            self._paused_until = now + self.OVERRIDE_PAUSE
            self._last_set = None
            if not was_paused:
                self.on_event("override", "You moved the mouse, hand control paused for a moment.")
        if self.paused:
            return   # the person's own mouse wins; clicks and moves are dropped
        if self._paused_until and not self.paused:
            self._paused_until = 0.0
            self.on_event("resumed", "")

        if c.kind == "move":
            b.move(c.x, c.y, self._button_down)
            self._last_set = (c.x, c.y)
            if not self._verified:
                self._verify(c.x, c.y)
        elif c.kind == "click":
            b.click(c.x, c.y)
            self._last_set = (c.x, c.y)
            self.on_event("clicked", "")
        elif c.kind == "right_click":
            b.right_click(c.x, c.y)
            self._last_set = (c.x, c.y)
            self.on_event("clicked", "")
        elif c.kind == "type":
            b.type_text(c.text)
        elif c.kind == "key":
            b.key(c.text)
        elif c.kind == "press":
            b.move(c.x, c.y, False)
            b.button(True, c.x, c.y)
            self._button_down = True
            self._last_set = (c.x, c.y)
            self.on_event("clicked", "")
        elif c.kind == "scroll":
            b.wheel(c.amount)

    def _verify(self, x: int, y: int) -> None:
        """The first moves are checked: some desktops accept the call and
        silently ignore it, which would otherwise look like a frozen pointer."""
        try:
            pos = self.backend.position()
        except Exception:
            pos = None
        if pos is None or (abs(pos[0] - x) <= 3 and abs(pos[1] - y) <= 3):
            self._verified = True
            return
        self._verify_misses += 1
        self._last_set = None          # don't mistake this for the user's own mouse
        if self._verify_misses >= 3:
            self._verified = True
            if sys.platform == "darwin":
                why = ("macOS isn't letting Finger Mouse move the pointer. Allow it under System Settings → "
                       "Privacy & Security → Accessibility, then quit and reopen it.")
            elif sys.platform.startswith("linux"):
                why = ("This desktop isn't letting apps move the pointer. Wayland sessions block it; "
                       "log in with an X11 session (e.g. “Ubuntu on Xorg”).")
            else:
                why = "The desktop didn't move the pointer where Finger Mouse sent it."
            self.on_event("refused", why)

    def _force_release(self) -> None:
        if not self._button_down:
            return
        try:
            pos = self._last_set or self.backend.position() or (0, 0)
            self.backend.button(False, *pos)
            self._button_down = self._release_owed = False
            self.on_event("released", "")
        except Exception:
            # e.g. an administrator prompt is up: still held as far as the system knows, so try again soon
            if not self._release_owed:
                log.exception("Could not release the mouse button; will keep trying")
            self._release_owed = True

    def _atexit_release(self) -> None:
        # Last line of defence if the app is closing with the button held.
        if self._button_down:
            self._force_release()
