"""GNOME Wayland screen and input through xdg-desktop-portal.

Opensky starts this helper and talks to it over stdin and stdout. Each line is
one JSON message. A reply with "bytes" is followed by that many raw bytes.
GNOME asks the person before a session starts and shows an indicator while it is
open. Nothing here needs root, a uinput device or a shell extension.
"""

import ctypes
import importlib.util
import json
import os
import re
import sys
import time

from gi.repository import Gio, GLib

# Python runs this file on its own, so it can't look for others next to it.
spec = importlib.util.spec_from_file_location(
    "opensky_pipewire",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "pipewire.py"),
)
pipewire = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pipewire)

PORTAL = "org.freedesktop.portal.Desktop"
PATH = "/org/freedesktop/portal/desktop"
REMOTE = "org.freedesktop.portal.RemoteDesktop"
CAST = "org.freedesktop.portal.ScreenCast"
IDLE = "org.gnome.Mutter.IdleMonitor"
KEYBOARD, POINTER = 1, 2
REQUIRED_DEVICES = KEYBOARD | POINTER
MONITOR = 1
CURSOR_METADATA = 4
POINTER_TIMEOUT = 0.35
# How long GNOME may say nothing after a move before Opensky asks.
QUIET = 0.12
# How long to wait for the first picture before asking for it again.
AGAIN = 0.15
# Updates in a row that say the same as the one before, without a picture.
REPEATS = 3
# How long a picture may wait until Opensky's bar has left it.
BAR_TIMEOUT = 0.4
BAR_UNSEEN = 0.15
ASK_EVERY_TIME = 0
BUTTONS = {"left": 0x110, "right": 0x111}
CONTROL = {"\n": 0xFF0D, "\t": 0xFF09}
SHIFT, INSERT = 0xFFE1, 0xFF63
INPUT_SOURCES = "org.gnome.desktop.input-sources"
LAYOUT_ERROR = "Unknown keyboard layout"
NO_PORTAL = "Install xdg-desktop-portal-gnome, then log out and back in."
V = GLib.Variant


class Names(ctypes.Structure):
    _fields_ = [
        (name, ctypes.c_char_p)
        for name in ("rules", "model", "layout", "variant", "options")
    ]


def layout_keys(layout, variant=""):
    """Map each character a layout types, with or without Shift, to its key."""
    xkb = ctypes.CDLL("libxkbcommon.so.0")
    pointer, number = ctypes.c_void_p, ctypes.c_uint32
    for name, result, *args in (
        ("xkb_context_new", pointer, ctypes.c_int),
        ("xkb_context_unref", None, pointer),
        ("xkb_keymap_new_from_names", pointer, pointer, pointer, ctypes.c_int),
        ("xkb_keymap_unref", None, pointer),
        ("xkb_keymap_min_keycode", number, pointer),
        ("xkb_keymap_max_keycode", number, pointer),
        (
            "xkb_keymap_key_get_syms_by_level",
            ctypes.c_int,
            pointer,
            number,
            number,
            number,
            ctypes.POINTER(ctypes.POINTER(number)),
        ),
        ("xkb_keysym_to_utf32", number, number),
    ):
        function = getattr(xkb, name)
        function.restype, function.argtypes = result, args
    context = xkb.xkb_context_new(0)
    names = Names(None, None, layout.encode(), variant.encode(), None)
    keymap = xkb.xkb_keymap_new_from_names(context, ctypes.byref(names), 0)
    found = {}
    if keymap:
        first = xkb.xkb_keymap_min_keycode(keymap)
        last = xkb.xkb_keymap_max_keycode(keymap)
        symbols = ctypes.POINTER(number)()
        for level in (0, 1, 2):  # 2 is AltGr, which GNOME presses itself.
            for code in range(first, last + 1):
                count = xkb.xkb_keymap_key_get_syms_by_level(
                    keymap, code, 0, level, ctypes.byref(symbols)
                )
                if count == 1:
                    character = xkb.xkb_keysym_to_utf32(symbols[0])
                    # Keypad keys type the same characters. Skip them.
                    if character >= 0x20 and not 0xFF80 <= symbols[0] <= 0xFFBD:
                        # Linux keycodes are XKB keycodes minus 8.
                        found.setdefault(chr(character), (symbols[0], code - 8))
        xkb.xkb_keymap_unref(keymap)
    xkb.xkb_context_unref(context)
    return found


class Keyboard:
    """GNOME ignores a key that the active layout doesn't have, without an error."""

    def __init__(self):
        # GSettings aborts the helper if the schema or a requested key is missing.
        source = Gio.SettingsSchemaSource.get_default()
        schema = source.lookup(INPUT_SOURCES, True) if source else None
        self.settings = None
        if schema and schema.has_key("sources") and schema.has_key("mru-sources"):
            self.settings = Gio.Settings.new(INPUT_SOURCES)
        self.layouts = {}

    def layout(self, name):
        if name not in self.layouts:
            self.layouts[name] = layout_keys(*name.split("+", 1))
        return self.layouts[name]

    def active(self):
        if self.settings is None:
            raise RuntimeError(LAYOUT_ERROR)
        recent = self.settings.get_value("mru-sources").unpack()
        available = self.settings.get_value("sources").unpack()
        # With several sources, only GNOME's most recent one identifies the layout.
        if len(available) == 1:
            kind, name = available[0]
        elif recent and recent[0] in available:
            kind, name = recent[0]
        else:
            raise RuntimeError(LAYOUT_ERROR)
        # An input method such as Pinyin turns letters into something else.
        if kind == "ibus" and name.strip():
            return {}
        # Empty XKB names select a default. A failed lookup must not turn into
        # a paste or a US key position for a shortcut.
        if kind != "xkb" or not all(part.strip() for part in name.split("+")):
            raise RuntimeError(LAYOUT_ERROR)
        keys = self.layout(name)
        if not keys:
            raise RuntimeError(LAYOUT_ERROR)
        return keys

    def text(self, value):
        """Return the keys for this text, or None if it has to be pasted."""
        keys = self.active()
        codes = []
        for char in value:
            if char in CONTROL:
                codes.append(CONTROL[char])
            elif char in keys:
                codes.append(keys[char][0])
            elif ord(char) < 0x20 or ord(char) == 0x7F:
                raise ValueError("Opensky can't type control characters.")
            else:
                return None
        return codes

    def shortcut(self, char):
        """Return a key symbol, or a keycode if the layout has no such letter."""
        keys = self.active()
        if char in keys:
            return keys[char][0], False
        # Apps match Ctrl + C by position when the layout has no Latin letters.
        return self.layout("us")[char][1], True


class Activity:
    """Tell the person's input apart from ours.

    GNOME reports how long ago any input arrived, including input we sent. If
    the newest input is later than our own, the person did it. Pointer movement
    is left to Opensky's distance check, so a bumped mouse doesn't count as a
    key press. The pointer position arrives with the next screen frame, so wait
    for it before deciding.
    """

    MARGIN = 0.03
    WAIT = 0.09
    RECENT = 0.5

    def __init__(self):
        self.sent = self.quiet = self.moved = 0.0
        self.touched = -1.0
        self.pending = None

    def settle(self, now, seconds):
        self.quiet = now + seconds
        self.pending = None
        self.touched = -1.0

    def pointer(self, now):
        self.moved = now

    def update(self, now, idle):
        latest = now - idle
        if latest > self.sent + self.MARGIN and latest > self.quiet:
            if self.pending is None and latest > self.touched + self.MARGIN:
                self.pending = latest
        if self.pending is not None and now - self.pending >= self.WAIT:
            if self.moved < self.pending - self.WAIT:
                self.touched = max(self.pending, latest)
            self.pending = None

    def active(self, now):
        return self.touched > 0 and now - self.touched < self.RECENT


def can_share(results):
    """Only remember a choice that supplies both devices and one usable monitor."""
    devices = results.get("devices", 0)
    if not isinstance(devices, int) or devices & REQUIRED_DEVICES != REQUIRED_DEVICES:
        return False
    try:
        ((node, monitor),) = results["streams"]
        width, height = monitor["size"]
        x, y = monitor.get("position", (0, 0))
    except (KeyError, TypeError, ValueError):
        return False
    return (
        all(type(n) is int for n in (node, x, y, width, height))
        and width > 0
        and height > 0
    )


class Desktop:
    def __init__(self, loop, emit):
        self.loop = loop
        self.emit = emit
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        self.activity = Activity()
        self.keyboard = Keyboard()
        self.session = self.stream = self.shown = None
        self.cursor = self.point = self.target = self.pending_move = None
        self.observed = self.requested = self.repeats = 0
        self.count = 0
        self.waiting = self.bar = None
        self.stopping = False

    def call(self, interface, method, args, fds=False):
        if fds:
            return self.bus.call_with_unix_fd_list_sync(
                PORTAL, PATH, interface, method, args, None, 0, 5000, None, None
            )
        return self.bus.call_sync(
            PORTAL, PATH, interface, method, args, None, 0, 5000, None
        )

    def request(self, interface, method, signature, args, options, done, fail):
        """Send a portal request. The reply arrives later as a signal."""
        self.count += 1
        token = "opensky%d_%d" % (os.getpid(), self.count)
        sender = self.bus.get_unique_name()[1:].replace(".", "_")
        path = "%s/request/%s/%s" % (PATH, sender, token)

        def response(_bus, _sender, _path, _interface, _signal, params):
            self.bus.signal_unsubscribe(subscription)
            self.waiting = None
            code, results = params.unpack()
            # Even a screen-only grant can be remembered. Restoring it would
            # skip the chooser and fail again. Keep a full grant even on Stop.
            if method == "Start" and code == 0:
                if not can_share(results):
                    self.emit({"event": "incomplete"})
                elif results.get("restore_token"):
                    self.emit({"event": "token", "token": results["restore_token"]})
            if self.stopping:
                self.session = results.get("session_handle", self.session)
                self.finish()
            elif code == 0:
                try:
                    done(results)
                except Exception as error:
                    fail(describe(error))
            elif code == 1:
                fail("Screen sharing was declined. Try again and choose Share.")
            else:
                fail("GNOME closed the sharing request. Try again.")

        subscription = self.bus.signal_subscribe(
            PORTAL,
            "org.freedesktop.portal.Request",
            "Response",
            path,
            None,
            0,
            response,
        )
        options = dict(options, handle_token=V("s", token))
        try:
            self.call(interface, method, V(signature, (*args, options)))
            self.waiting = path
        except GLib.Error as error:
            self.bus.signal_unsubscribe(subscription)
            if method == "CreateSession" and unanswered(error):
                raise RuntimeError(NO_PORTAL) from error
            raise

    def stop(self):
        """Close the session before exiting.

        Exiting while GNOME is still setting a session up can leave it open and
        use up the saved permission, so give it a moment to reply. No reply means
        GNOME is asking the person. Withdraw the question.
        """
        if self.stopping:
            return
        self.stopping = True
        if self.waiting:
            GLib.timeout_add(500, self.finish)
        else:
            self.finish()

    def finish(self):
        for path, kind in ((self.waiting, "Request"), (self.session, "Session")):
            if path:
                try:
                    self.bus.call_sync(
                        PORTAL,
                        path,
                        "org.freedesktop.portal." + kind,
                        "Close",
                        None,
                        None,
                        0,
                        1000,
                        None,
                    )
                except GLib.Error:
                    pass  # It already ended.
        self.waiting = self.session = None
        self.loop.quit()
        return False

    def start(self, restore, done, fail):
        def created(results):
            self.session = results["session_handle"]
            self.bus.signal_subscribe(
                PORTAL,
                "org.freedesktop.portal.Session",
                "Closed",
                self.session,
                None,
                0,
                lambda *_: self.closed(),
            )
            options = {
                "types": V("u", REQUIRED_DEVICES),
                "persist_mode": V("u", ASK_EVERY_TIME),
            }
            if restore:
                options["restore_token"] = V("s", restore)
            self.request(
                REMOTE,
                "SelectDevices",
                "(oa{sv})",
                (self.session,),
                options,
                devices,
                fail,
            )

        def devices(_results):
            self.request(
                CAST,
                "SelectSources",
                "(oa{sv})",
                (self.session,),
                {
                    "types": V("u", MONITOR),
                    "multiple": V("b", False),
                    "cursor_mode": V("u", CURSOR_METADATA),
                },
                sources,
                fail,
            )

        def sources(_results):
            self.request(
                REMOTE, "Start", "(osa{sv})", (self.session, ""), {}, started, fail
            )

        def started(results):
            if not can_share(results):
                raise RuntimeError(
                    "Turn on “Allow Remote Interaction” and choose a display "
                    "when GNOME asks."
                )
            self.node, properties = results["streams"][0]
            self.positioned = "position" in properties
            self.origin = properties.get("position", (0, 0))
            self.size = properties["size"]
            self.play()
            self.first_frame(
                time.monotonic() + 5,
                lambda: done({"monitor": self.monitor()}),
                fail,
            )
            GLib.timeout_add(40, self.poll)

        self.request(
            REMOTE,
            "CreateSession",
            "(a{sv})",
            (),
            {"session_handle_token": V("s", "opensky%d" % os.getpid())},
            created,
            fail,
        )

    def monitor(self):
        return {
            "positioned": self.positioned,
            "x": self.origin[0],
            "y": self.origin[1],
            "width": self.size[0],
            "height": self.size[1],
        }

    def play(self):
        reply, fds = self.call(
            CAST, "OpenPipeWireRemote", V("(oa{sv})", (self.session, {})), fds=True
        )
        self.stream = pipewire.Stream(
            fds.get(reply.unpack()[0]),
            self.node,
            lambda *update: GLib.idle_add(self.update, *update),
            lambda: GLib.idle_add(self.closed),
        )

    def update(self, picture, size, point, received):
        if received < self.observed:
            return False
        # An update that only moves the pointer must not replace the last picture.
        if picture:
            self.shown = picture
            self.repeats = 0
        elif point == self.point:
            # With several monitors GNOME can keep repeating where the pointer is
            # and never get to the picture. Drawing everything again ends that.
            self.repeats += 1
            if self.repeats >= REPEATS:
                self.repeats = 0
                self.stream.refresh()
        self.point = point
        width, height = size
        self.scaled = tuple(size) != tuple(self.size)
        self.observed = received
        # GNOME leaves the pointer out while it is on another monitor.
        if not point or not (0 <= point[0] < width and 0 <= point[1] < height):
            self.cursor = None
            return False
        # Pictures use physical pixels. Input uses logical coordinates.
        point = (
            self.origin[0] + point[0] * self.size[0] / width,
            self.origin[1] + point[1] * self.size[1] / height,
        )
        if point != self.cursor:
            ours = self.target and all(
                abs(a - b) <= 2 for a, b in zip(point, self.target)
            )
            if not ours:
                self.activity.pointer(time.monotonic())
            self.cursor = point
        return False

    def first_frame(self, deadline, done, fail):
        again = time.monotonic() + AGAIN

        def ready():
            nonlocal again
            if self.stopping:
                return False
            if self.shown:
                done()
            elif time.monotonic() > deadline:
                fail("GNOME didn't send a screen image. Try again.")
            else:
                if time.monotonic() > again:
                    again = time.monotonic() + AGAIN
                    self.stream.refresh()
                return True
            return False

        GLib.timeout_add(15, ready)

    def idle(self):
        reply = self.bus.call_sync(
            IDLE,
            "/org/gnome/Mutter/IdleMonitor/Core",
            IDLE,
            "GetIdletime",
            None,
            None,
            0,
            1000,
            None,
        )
        return reply.unpack()[0] / 1000

    def poll(self):
        try:
            idle = self.idle()
        except GLib.Error:
            # Without this reading, the person's input can't be noticed.
            self.emit({"event": "closed"})
            self.stop()
            return False
        self.activity.update(time.monotonic(), idle)
        return True

    def closed(self):
        if not self.stopping:
            self.emit({"event": "closed"})
            self.session = None
            self.stop()

    def notify(self, method, signature, *args):
        self.call(REMOTE, method, V(signature, (self.session, {}, *args)))
        self.activity.sent = time.monotonic()

    # Commands

    def leaving(self, message):
        """Opensky is about to hide its bar, which covers this part of the display.

        GNOME sends a picture only when something changed, and at most 30 a second.
        The newest one can still show the bar after it's gone, so remember what is
        there now. Without a place, only wait for a moment.
        """
        area = message.get("area")
        self.bar = (
            area,
            area and self.spots(area),
            time.monotonic() + (BAR_TIMEOUT if area else BAR_UNSEEN),
        )

    def spots(self, area):
        """Colors from the middle of an area, spread over a few rows."""
        x, y, width, height = area
        shown = self.shown
        spots = (
            int((y + height * (0.3 + row / 10)) * shown.height) * shown.stride
            + int((x + width * (0.25 + column / 48)) * shown.width) * 4
            for row in range(5)
            for column in range(24)
        )
        return [shown.pixels[at : at + 3] for at in spots]

    def bar_shows(self):
        """Whether the newest picture can still have the hidden bar in it."""
        if not self.bar:
            return False
        area, before, until = self.bar
        if time.monotonic() < until:
            if not area:
                return True
            # A spinner or a word may have moved. The rest of the bar has not.
            changed = sum(
                sum(abs(a - b) for a, b in zip(*pair)) > 24
                for pair in zip(before, self.spots(area))
            )
            if changed * 2 <= len(before):
                return True
        self.bar = None
        return False

    def picture(self, done, fail):
        """Send the newest picture, once Opensky's bar has left it."""

        def ready():
            if self.stopping:
                return False
            try:
                if self.bar_shows():
                    return True
                done(self.frame({}))
            except Exception as error:
                fail(describe(error))
            return False

        # Keep the GLib loop free for Stop and the next picture.
        if ready():
            GLib.timeout_add(8, ready)

    def frame(self, _message):
        shown = self.shown
        width, height, stride = shown.width, shown.height, shown.stride
        payload = shown.pixels
        if stride < width * 4 or len(payload) < stride * height:
            raise RuntimeError("Invalid GNOME screen frame.")
        if stride != width * 4 or len(payload) != stride * height:
            payload = b"".join(
                payload[y * stride : y * stride + width * 4] for y in range(height)
            )
        return {"width": width, "height": height, "format": "BGRA"}, payload

    def pointer(self, _message):
        now = time.monotonic()
        point = self.cursor or self.origin
        return {
            "x": round(point[0]),
            "y": round(point[1]),
            "active": self.activity.active(now),
        }

    def settle(self, message):
        # After a review, only discard input up to the approval itself.
        self.activity.settle(time.monotonic(), 0 if message.get("reviewed") else 0.3)
        self.pending_move = None

    def fresh_cursor(self):
        return (
            self.cursor is not None
            and self.observed > self.requested
            and 0 <= time.monotonic() - self.observed <= POINTER_TIMEOUT
        )

    def inside(self, target):
        return all(
            start <= value < start + size
            for value, start, size in zip(target, self.origin, self.size)
        )

    def move(self, target, exactly=True):
        x, y = target
        # GNOME can show the pointer there before it answers the request.
        self.requested = time.monotonic()
        if self.scaled and exactly:
            # GNOME 46 divides absolute positions by the monitor scale again.
            # Relative motion stays in logical units, including fractional pixels.
            self.notify(
                "NotifyPointerMotion",
                "(oa{sv}dd)",
                x - self.cursor[0],
                y - self.cursor[1],
            )
        else:
            self.notify(
                "NotifyPointerMotionAbsolute",
                "(oa{sv}udd)",
                self.node,
                float(x - self.origin[0]),
                float(y - self.origin[1]),
            )
        self.target = target

    def confirmed(self, target):
        return (
            not self.stopping
            and self.inside(target)
            and self.fresh_cursor()
            and tuple(round(value) for value in self.cursor) == target
        )

    def after_move(self, message, done, fail):
        if self.stopping:
            return
        target = (message["x"], message["y"])
        # A stationary pointer may produce no new frame. A no-op needs no
        # motion or new timestamp. A click still checks the original reading.
        if self.pending_move is None and self.confirmed(target):
            done()
            return
        # Only a successful check can unlock this move for a click. A late
        # frame after failure or a superseded timer cannot do so.
        move = self.pending_move = object()
        problem = "Paused. GNOME could not confirm the pointer position."
        if not self.inside(target):
            fail(problem)
            return
        # Relative motion starts from where the pointer is now. GNOME says nothing
        # while the screen is still, so an old answer has to be asked for again.
        moved = not self.scaled or self.fresh_cursor()
        asked, entered = not moved, False
        if moved:
            self.move(target)
        else:
            self.requested = time.monotonic()
            self.stream.refresh()

        def check():
            # An error here has no other way back to the app.
            try:
                return step()
            except Exception as error:
                fail(describe(error))
                return False

        def step():
            nonlocal moved, asked, entered
            if self.stopping:
                return False
            if self.pending_move is not move:
                fail(problem)
                return False
            deadline = self.requested + POINTER_TIMEOUT
            if moved and self.observed <= deadline and self.confirmed(target):
                self.pending_move = None
                done()
                return False
            if time.monotonic() >= deadline:
                fail(problem)
                return False
            if not moved and self.fresh_cursor():
                self.move(target)
                moved, asked = True, False
            elif not moved and not entered and self.observed > self.requested:
                # It's on another monitor. Any place on this one will do first.
                self.move(target, exactly=False)
                entered, asked = True, False
            elif not asked and time.monotonic() >= self.requested + QUIET:
                self.stream.refresh()
                asked = True
            return True

        # Keep the GLib loop free for Stop and incoming cursor metadata.
        GLib.timeout_add(8, check)

    def click(self, message):
        target = (message["x"], message["y"])
        if self.pending_move is not None or not self.confirmed(target):
            raise RuntimeError("Paused. The pointer moved off target.")
        button = BUTTONS[message["button"]]
        for _ in range(message["count"]):
            for state in (1, 0):
                self.notify("NotifyPointerButton", "(oa{sv}iu)", button, state)

    def scroll(self, message):
        self.notify(
            "NotifyPointerAxisDiscrete", "(oa{sv}ui)", 0, int(message["steps"])
        )

    def key(self, code, state, position=False):
        self.notify(
            "NotifyKeyboardKeycode" if position else "NotifyKeyboardKeysym",
            "(oa{sv}iu)",
            code,
            state,
        )

    def press(self, message):
        self.chord(
            [
                self.keyboard.shortcut(key) if isinstance(key, str) else (key, False)
                for key in message["keys"]
            ]
        )

    def chord(self, keys):
        held = []
        try:
            for code, position in keys:
                self.key(code, 1, position)
                held.insert(0, (code, position))
        finally:
            for code, position in held:
                self.key(code, 0, position)

    def typable(self, message):
        return {"typable": self.keyboard.text(message["text"]) is not None}

    def type(self, message):
        codes = self.keyboard.text(message["text"])
        if codes is None:
            raise ValueError("The active keyboard layout can't type this text.")
        for code in codes:
            self.key(code, 1)
            self.key(code, 0)

    def paste(self, _message):
        # The source may have disappeared while Opensky saved the clipboard.
        self.keyboard.active()
        # Terminals don't paste with Ctrl + V. This works in both.
        self.chord([(SHIFT, False), (INSERT, False)])


COMMANDS = (
    "frame",
    "leaving",
    "pointer",
    "settle",
    "move",
    "click",
    "scroll",
    "press",
    "typable",
    "type",
    "paste",
)


def unanswered(error):
    """Whether nothing on this system can share a screen for GNOME."""
    codes = Gio.DBusError
    return any(
        error.matches(Gio.dbus_error_quark(), code)
        for code in (
            codes.SERVICE_UNKNOWN,
            codes.NAME_HAS_NO_OWNER,
            codes.UNKNOWN_METHOD,
            codes.UNKNOWN_INTERFACE,
        )
    )


def describe(error):
    if isinstance(error, GLib.Error):
        # strip_remote_error() only gets a copy here, so take the name off by hand.
        return re.sub(r"^GDBus\.Error:[\w.]+: ", "", error.message)
    return str(error)


def main():
    loop = GLib.MainLoop()
    out = sys.stdout.buffer

    def emit(message, payload=b""):
        if payload:
            message["bytes"] = len(payload)
        out.write(json.dumps(message).encode() + b"\n")
        out.write(payload)
        out.flush()

    desktop = Desktop(loop, emit)

    def handle(message):
        number, name = message["id"], message["op"]
        if desktop.stopping:
            return

        def fail(text):
            emit({"id": number, "error": text})

        try:
            if name == "start":
                desktop.start(
                    message.get("token"),
                    lambda result: emit({"id": number, **result}),
                    fail,
                )
                return
            if name not in COMMANDS or not desktop.shown:
                raise RuntimeError("Screen sharing has not started.")
            if name == "move":
                desktop.after_move(message, lambda: emit({"id": number}), fail)
                return
            if name == "frame":
                desktop.picture(
                    lambda result: emit({"id": number, **result[0]}, result[1]), fail
                )
                return
            result = getattr(desktop, name)(message)
            emit({"id": number, **(result or {})})
        except Exception as error:
            fail(describe(error))

    pending = bytearray()

    def read(fd, _condition):
        data = os.read(fd, 65536)
        if not data:
            desktop.stop()
            return False
        pending.extend(data)
        while b"\n" in pending:
            line, _, rest = bytes(pending).partition(b"\n")
            pending[:] = rest
            handle(json.loads(line))
        return True

    GLib.io_add_watch(
        0, GLib.PRIORITY_DEFAULT, GLib.IOCondition.IN | GLib.IOCondition.HUP, read
    )
    # Until this arrives, nothing has contacted GNOME and it's safe to kill us.
    emit({"event": "ready"})
    loop.run()
    if desktop.stream:
        desktop.stream.close()


if __name__ == "__main__":
    main()
