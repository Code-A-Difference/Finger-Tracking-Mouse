# Finger Mouse

Control your computer's real mouse pointer with one hand and a webcam: point
to move, pinch to click, pinch and hold to drag, raise two fingers to scroll.
Or switch to **eye tracking**: look where you want the pointer, and click by
holding your gaze still or blinking. Built for people who find a physical
mouse hard to use. Everything runs on your own computer; no video leaves it.

## Download

**[codeadifference.ct.ws/projects/finger-tracking-mouse](https://codeadifference.ct.ws/projects/finger-tracking-mouse/)**
or the [GitHub download page](https://code-a-difference.github.io/Finger-Tracking-Mouse/)
- both suggest the right file for your computer and link straight to the
latest [release](https://github.com/Code-A-Difference/Finger-Tracking-Mouse/releases/latest):

| System | File |
|---|---|
| Windows 10/11, 64-bit | `FingerMouse-windows-x64-setup.exe`, installer, no administrator rights needed |
| macOS 13+, Apple silicon | `FingerMouse-macos-arm64.dmg`, drag to Applications |
| macOS 13+, Intel | `FingerMouse-macos-x64.dmg`, drag to Applications |
| Linux x86-64 (glibc 2.35+, X11) | `FingerMouse-linux-x86_64.AppImage`, `chmod +x`, then run |

Once installed, Finger Mouse works without the internet. When there is a
connection it asks GitHub once, at startup, whether a newer version is out;
turn that off under **Help**. Nothing about you is sent.

## Using it

| Do this | To |
|---|---|
| Point with your index finger | move the pointer |
| Quick pinch (thumb + index), then open | left-click **where the pinch began** |
| Pinch and hold (0.42 s by default), move, open | press, drag, drop |
| Index and middle fingers up, move up or down | scroll, further from where you started is faster |
| Move your real mouse | take over; Finger Mouse carries on a moment after you stop |
| Hold Esc for a second (Windows) | stop, whichever app you are in |
| Esc in the Finger Mouse window, or **Stop** there or in the tray menu | stop |

While Finger Mouse is running, a small camera picture sits in the corner of the
screen so the person can see themselves, with a line saying what's happening.
Drag it to another corner, or change its size or turn it off under **Settings**.

**Clicks land where you meant.** As your fingers close, pointer smoothing
tightens so the pinch itself barely moves the pointer. The click point is
locked the instant the pinch crosses its threshold, and the pointer holds
still there until the click or drag is decided. Several frames must agree
before a pinch or release counts, and releasing needs the fingers to open
past a wider threshold, so wobble near the line can't click or drop by
itself.

**Dragging always lets go.** Opening your fingers releases the button, and
so does losing sight of your hand, stopping, switching cameras, a camera
failure, an error, or quitting.

**Scrolling is its own gesture.** Two fingers up is deliberately unlike the
pointing hand used to move, and scrolling only starts from a steady hand
that isn't pinching. The pointer stays still while you scroll. There's a
dead zone, a speed cap and a gentle start.

### Head pointer

A third way to steer, for anyone who can move their head more easily than a
hand: **Set up → Head pointer**. No calibration: **Set my position…** shows
the person in an outline and says how to move until they fit it. Leaning in or
out doesn't move the pointer; shifting sideways does, so re-centre after that.

- **Your nose steers.** It's the steadiest point on a face, talking or
  smiling doesn't move it, and it's measured in face widths, so sitting
  closer to or further from the camera doesn't change the speed. *Like a
  mouse* (the default) moves the pointer by how far and how fast you move,
  so careful movements are precise and a flick crosses the screen; *Point at
  the spot* maps straight ahead to the centre. A dead zone ignores tremor and
  breathing.
- **Wink to click**: left eye left-click, right eye right-click. Ordinary
  blinks close both eyes and never click, and the pointer holds still while
  you wink so the click lands where you aimed. A long blink can click
  instead, for anyone who finds winking hard.
- **Open your mouth** to drag (the button stays down while it's open), to
  scroll (nod up or down while it's open), or to click.
- **A held smile** can pause and resume the pointer, double-click or
  right-click (off by default, so a laugh doesn't do anything).
- **Snap** (also in eye tracking): once the pointer settles it locks
  perfectly still, and only lets go when you clearly move away.

### Typing with sign language

**Set up → Sign language typing** types
fingerspelling (the ASL manual alphabet) into whatever app has the keyboard.

1. Press Start, then **Teach signs** (Set up, step 3, or the Sign language page):
   each letter is shown with how it's made; hold it for two seconds, moving
   your hand a little. Then a space sign and a delete sign of your choice.
   About a minute for everything. Your signs are saved and kept separately
   from your settings.
2. Sign into any app: **hold a letter steady for a moment and it types.**
   For a double letter, relax your hand for a moment between the two.

It recognises *your* hand by comparing it with what you showed it, and it
won't type anything when a sign doesn't clearly match one you taught. J and
Z (moving letters) are taught and recognised by the shape they end on.
Letters that look alike (M/N, A/S/E/T) are the hardest: teach them
carefully, and set **Typing speed** to Careful if they get mixed up.

### Eye tracking

An alternative to hand gestures: **Set up → Eye
gaze**. It follows where your iris sits within your own eye socket, which
moves with your eyeball and barely with your head, turning your head
without moving your eyes hardly changes it, which is what lets a short
calibration turn it into an accurate screen position.

1. Choose eye gaze in Set up, press Start, then **Calibrate…** (Set up,
   step 3, or the Eye gaze page). Fit your face in the outline, and it starts
   by itself: look at each of 13 rings until it moves on, about half a minute.
   A longer, more exact calibration is offered afterwards.
2. **Click by holding your gaze still** (the default), by a **deliberate
   blink**, or either, an ordinary quick blink doesn't count, only one held
   past a threshold. Dwelling tolerates a little drift rather than demanding
   a frozen stare, and won't click twice in a row without looking away first.

It allows for sitting a little to one side, nearer or further than when you
calibrated (assuming the camera is at the top centre of the screen).

It's happiest with your head reasonably still and facing the camera; a head
turn can throw off the mapping more than hand tracking's equivalent wobble
would. There's no drag gesture in eye mode yet, only clicking.

### Settings

The window works like the system's own Settings app, in light or dark to
match the system. A sidebar holds **Home** (a big status and one Start/Stop
button, for the person using it), **Set up** (four steps for whoever sets it
up: camera, way to steer, check it works, fine-tune), **Settings** and
**Help**. Everything applies immediately and is saved to your user
folder (`%APPDATA%\Finger Mouse`, `~/Library/Application Support/Finger
Mouse`, or `~/.config/Finger Mouse`):

- **Settings** is one page, and only shows what matters for the way of steering
  in use. Each option is its own button, so one press picks it. It also holds
  the corner camera (size and corner), text size, high contrast, the size of
  the ring around the pointer, and optional sounds.
- **More options**, at the bottom of it, holds the rest: what the mouth and
  smile do, the ring's colour, which screen, pausing while the real mouse
  moves, the camera, **Start with the computer** (off by default) and Restore
  defaults. For hand gestures it has the optional **hide gesture** (off by
  default): hold up only your middle finger to stop tracking and hide Finger
  Mouse. It asks before it can be turned on, and never touches other apps.
- **Help** is for whoever is helping: quick fixes, the optional **caregiver
  lock** (only Home shows; press and hold *Caregiver* at the bottom of the
  sidebar for 3 seconds, plus an optional PIN, to open setup again), a
  **handover note** ready to copy into a care plan or an email, update
  notices, diagnostics and the log folder.

### Cameras

The camera list shows real names ("Integrated Camera", "Logitech BRIO")
wherever the system provides them. Software cameras (OBS, NDI, and the like)
are marked *virtual*, and **Automatic** tries real cameras first, because
virtual ones often come first in the list and show a blank picture.

- **Field of view** is set by the lens and can't be widened in software;
  Finger Mouse never crops or stretches the picture to fake it. Some cameras
  show a wider area in 16:9 modes such as 1280×720, which is what it asks for.
- **Phone as a camera:** DroidCam, Iriun and similar apps (and Continuity
  Camera on a Mac) add your phone as a normal camera in the list. Apps that
  publish a video address over Wi-Fi (IP Webcam and others) work through
  **Phone or network stream**, which is experimental.

## Permissions

- **Windows:** allow camera access (Settings → Privacy & security → Camera).
  Windows doesn't let normal apps control windows running as administrator,
  so the pointer can't click inside those.
- **macOS:** keep Finger Mouse in Applications. Allow the camera, and turn it
  on under System Settings → Privacy & Security → Accessibility so it can
  move the pointer, then reopen it. If the pointer doesn't move, Finger Mouse
  says so and explains what to do.
- **Linux:** use an X11 session; Wayland blocks apps from moving the pointer,
  and Finger Mouse tells you if it can't. If the AppImage won't start,
  install `libxcb-cursor0` and `libgles2`.

## If something goes wrong

Turn on **Help → Show diagnostics**. The line under the
preview shows camera frame rate, how old the latest frame is, hand-tracking
time, tracking frame rate, the window's own frame rate, and the pointer
queue. If any part stalls, it names which one ("camera read blocked
(2.1 s)").

The same appears in the log (**Open the log folder** in Settings). The log
records each stall once, with how long it lasted and when it recovered.

Camera capture, hand tracking, the window and pointer output each run on
their own thread, so none of them can freeze the others. A camera that stops
sending is reconnected automatically. Hand tracking that fails repeatedly is
restarted. A result that arrives too late to trust is ignored rather than
acted on.

## Run from source

Python 3.12 or newer.

```sh
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
python -m pip install -r requirements.txt
python tools/fetch_model.py        # the hand and face models, checked against pinned SHA-256s
python Finger_tracker.py
```

`python -m pytest` runs the tests. `python Finger_tracker.py --self-test`
checks a setup without a camera.

## How it's built

| File | Job |
|---|---|
| `Finger_tracker.py` | the window, settings dialog, tray icon, pointer halo |
| `tracking_engine.py` | tracking thread: frames → landmarks → gestures → pointer commands |
| `gesture_state.py` | pointer smoothing, click/drag, scroll, hold-gesture, gaze calibration and dwell-click state machines (pure Python) |
| `hand_pose.py` | pinch distance and finger states from landmarks, independent of hand angle and distance |
| `hand_tracker.py` | MediaPipe Tasks hand landmarker (model loaded from memory) |
| `eye_pose.py` | iris-in-socket offset and blink scores from face landmarks (pure Python) |
| `eye_tracker.py` | MediaPipe Tasks face landmarker + blendshapes (shares hand_tracker's macOS probe) |
| `camera.py` | camera listing, webcam and network-stream sources, capture thread |
| `pointer_output.py` | output thread; SendInput (Windows), Quartz (macOS), XTest via PyAutoGUI (Linux) |
| `diagnostics.py` | rotating log file and the stall watchdog |
| `ui_theme.py` | colours, text sizes, icons, and the switch and choice buttons |
| `sounds.py` | the optional click, lost and found sounds |
| `start_at_login.py` | the optional start with the computer, per system |
| `app_settings.py` | settings: validation, migration from 2.1, atomic saves |
| `app_version.py` | name, version and publisher, used by the build and installers |

Tests cover every gesture transition, pose reading (including MediaPipe's
own sample photos through the real model), gaze calibration and dwell-click
math, settings, the output thread's ordering and release guarantees, and
camera stalls. There are also end-to-end runs of the whole tracking loop
(hand and eye) and of the app itself. On Windows, a test checks what
SendInput delivers through a low-level hook, without clicking anything.

## Building and releasing

See [RELEASING.md](RELEASING.md): installers for every platform, code signing
(Authenticode via Azure Artifact Signing or a .pfx; Apple Developer ID with
notarization), and the release workflow. What changed in each version is in
[CHANGES.md](CHANGES.md).

## License

MIT, see [LICENSE](LICENSE). Bundled libraries (Qt, MediaPipe, OpenCV and
others) keep their own licenses. The hand model is Google's MediaPipe hand
landmarker (Apache 2.0).
