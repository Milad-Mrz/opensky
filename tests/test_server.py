"""Tests with a fake helper. They share no screen and send no input.

Run: /usr/bin/python3 -B -m unittest discover -s tests -v
"""

import base64
import contextlib
import importlib.util
import io
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SERVER = os.path.join(ROOT, "server.py")
spec = importlib.util.spec_from_file_location("server", SERVER)
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)
spec = importlib.util.spec_from_file_location(
    "green", os.path.join(ROOT, "make_green_pointer.py")
)
green = importlib.util.module_from_spec(spec)
spec.loader.exec_module(green)

MONITOR = {"x": 100, "y": 50, "width": 1920, "height": 1200}
META = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientCapabilities": {},
}
INPUT_OPS = {"move", "click", "scroll", "type", "press"}


class Client:
    """Runs the server in this process with the fake helper behind it."""

    def __init__(self, *options, legacy=False, idle_close=server.IDLE_CLOSE):
        self.folder = tempfile.TemporaryDirectory()
        self.log = os.path.join(self.folder.name, "log")
        command = [sys.executable, "-B", os.path.join(HERE, "fake_helper.py"), self.log]
        there, self.input = os.pipe()
        self.output, back = os.pipe()
        self.desktop = server.Desktop(command + list(options))
        self.source, self.sink = os.fdopen(there, "rb"), os.fdopen(back, "wb")
        self.lines = os.fdopen(self.output, "rb")
        self.server = server.Server(self.desktop, self.source, self.sink, idle_close)
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        self.legacy, self.number = legacy, 0
        if legacy:
            self.ask("initialize", protocolVersion="2025-11-25")
            self.send({"method": "notifications/initialized"})

    def raw(self, data):
        os.write(self.input, data)

    def send(self, message):
        self.raw(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")

    def begin(self, method, **params):
        self.number += 1
        if not self.legacy:
            params["_meta"] = META
        self.send({"id": self.number, "method": method, "params": params})
        return self.number

    def answer(self):
        return json.loads(self.lines.readline())

    def ask(self, method, **params):
        number = self.begin(method, **params)
        answer = self.answer()
        assert answer["id"] == number, answer
        return answer

    def call(self, name, **arguments):
        return self.ask("tools/call", name=name, arguments=arguments)["result"]

    def seen(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as log:
            return [json.loads(line) for line in log]

    def ops(self, *names):
        return [m for m in self.seen() if m.get("op") in (names or INPUT_OPS)]

    def end(self):
        with contextlib.suppress(OSError):
            os.close(self.input)
        self.thread.join(15)
        self.source.close()
        self.sink.close()
        self.lines.close()
        self.folder.cleanup()


class Base(unittest.TestCase):
    def client(self, *options, **settings):
        client = Client(*options, **settings)
        self.addCleanup(client.end)
        return client

    def ready(self, *options, **settings):
        client = self.client(*options, **settings)
        self.assertFalse(client.call("screenshot")["isError"])
        return client

    def wait_for(self, condition):
        deadline = time.monotonic() + 5
        while not condition():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)

    def refused(self, result, words):
        self.assertTrue(result["isError"], result["content"][0]["text"])
        self.assertIn(words, result["content"][0]["text"])


class Coordinates(unittest.TestCase):
    def test_image_size(self):
        self.assertEqual(server.image_size(1920, 1200), (1440, 900))
        self.assertEqual(server.image_size(1200, 1920), (900, 1440))
        self.assertEqual(server.image_size(1280, 720), (1280, 720))

    def test_origin_and_scale(self):
        size = (1440, 900)
        self.assertEqual(server.to_screen(0, 0, size, MONITOR), (100, 50))
        self.assertEqual(server.to_screen(720, 450, size, MONITOR), (1060, 650))
        self.assertEqual(server.to_screen(1439, 899, size, MONITOR), (2019, 1249))
        left = {**MONITOR, "x": -1920, "y": 0}
        self.assertEqual(server.to_screen(1439, 0, size, left), (-1, 0))

    def test_scaled_monitor_uses_logical_size(self):
        # 3840x2400 physical at 200 %.
        size = server.image_size(3840, 2400)
        self.assertEqual(server.to_screen(720, 450, size, MONITOR), (1060, 650))

    def test_every_pixel_stays_inside(self):
        for width, height in ((1920, 1200), (1366, 768), (2560, 1440), (800, 1280)):
            monitor = {"x": 7, "y": 9, "width": width, "height": height}
            size = server.image_size(width, height)
            for x in range(size[0]):
                got = server.to_screen(x, 0, size, monitor)
                self.assertTrue(7 <= got[0] < 7 + width)
                self.assertLessEqual(abs(server.to_image(*got, size, monitor)[0] - x), 1)

    def test_outside_is_refused(self):
        for x, y in ((1440, 0), (0, 900), (-1, 0)):
            with self.assertRaises(server.ToolError):
                server.to_screen(x, y, (1440, 900), MONITOR)

    def test_colors(self):
        data, size = server.encode(4, 4, bytes((255, 0, 0, 0)) * 16)
        red, green, blue = Image.open(io.BytesIO(data)).getpixel((1, 1))
        self.assertEqual(size, (4, 4))
        self.assertTrue(blue > 240 and red < 15 and green < 15)


class InputRules(unittest.TestCase):
    def test_line_breaks_need_submit(self):
        for text in ("a\nb", "a\r", "a\r\nb", "\n"):
            with self.assertRaises(server.ToolError):
                server.clean_text(text, False)

    def test_submit_presses_enter_once_at_the_end(self):
        self.assertEqual(server.clean_text("ls", True), "ls\n")
        self.assertEqual(server.clean_text("ls\r\n", True), "ls\n")
        self.assertEqual(server.clean_text("a\rb", True), "a\nb\n")

    def test_control_characters_never_pass(self):
        for char in "\0\t\x0b\x0c\x1b\x7f\x85\u2028\u2029\u200b\u202e\ud800":
            for submit in (False, True):
                with self.subTest(repr(char)), self.assertRaises(server.ToolError):
                    server.clean_text("a" + char, submit)

    def test_text_limits(self):
        self.assertEqual(len(server.clean_text("x" * 2000, False)), 2000)
        for text in ("x" * 2001, ""):
            with self.assertRaises(server.ToolError):
                server.clean_text(text, False)

    def test_enter_keys_need_submit(self):
        for keys in ("enter", "Return", "kp_enter", "ctrl+j", "Ctrl+M", "ctrl+shift+j",
                     "shift+enter", "alt+ctrl+m", " ctrl + j "):
            with self.subTest(keys):
                with self.assertRaises(server.ToolError):
                    server.parse_keys(keys, False)
                server.parse_keys(keys, True)

    def test_keys(self):
        self.assertEqual(server.parse_keys("ctrl+shift+T", False), [0xFFE3, 0xFFE1, "t"])
        self.assertEqual(server.parse_keys("f5", False), [0xFFC2])
        self.assertEqual(server.parse_keys("super", False), [0xFFEB])
        self.assertEqual(server.parse_keys("ctrl+plus", False), [0xFFE3, 0x2B])

    def test_unknown_keys(self):
        for keys in ("", "ctrl", "ctrl+", "a+b", "ctrl+ctrl+a", "hyper+a", "\n", "é",
                     "ctrl+\u043e", "65293", "0xff0d"):
            with self.subTest(keys), self.assertRaises(server.ToolError):
                server.parse_keys(keys, True)


class Session(Base):
    def test_first_screenshot_starts_the_session(self):
        client = self.client()
        client.ask("tools/list")
        self.assertEqual(client.seen(), [])
        text, image = client.call("screenshot")["content"]
        self.assertIn("1440x900", text["text"])
        self.assertEqual(image["mimeType"], "image/jpeg")
        picture = Image.open(io.BytesIO(base64.b64decode(image["data"])))
        self.assertEqual(picture.size, (1440, 900))
        client.call("screenshot")
        self.assertEqual(len(client.ops("start")), 1)

    def test_no_token_is_sent_or_shown(self):
        client = self.client()
        self.assertNotIn("secret-token", json.dumps(client.call("screenshot")))
        self.assertEqual(client.ops("start"), [{"id": 1, "op": "start"}])

    def test_helper_environment_is_small(self):
        os.environ["PRIVATE_TEST_VALUE"] = "x"
        self.addCleanup(os.environ.pop, "PRIVATE_TEST_VALUE")
        client = self.ready()
        # Python adds LC_CTYPE by itself in a C locale.
        self.assertLessEqual(
            set(client.seen()[0]["env"]), {*server.HELPER_ENV, "LC_CTYPE"}
        )

    def test_input_never_starts_a_session(self):
        client = self.client()
        for name, arguments in (
            ("click", {"x": 1, "y": 1}),
            ("type_text", {"text": "a"}),
            ("press_key", {"keys": "a"}),
        ):
            self.refused(client.call(name, **arguments), "Take a screenshot first")
        self.assertEqual(client.seen(), [])

    def test_declined(self):
        client = self.client("decline")
        self.refused(client.call("screenshot"), "declined")
        self.assertIsNone(client.desktop.helper)

    def test_closed_by_the_user(self):
        client = self.ready("close-on-click")
        self.refused(client.call("click", x=5, y=5), "ended")
        self.refused(client.call("press_key", keys="a"), "Take a screenshot first")
        self.assertFalse(client.call("screenshot")["isError"])
        self.assertEqual(len(client.ops("start")), 2)

    def test_broken_frame_closes(self):
        client = self.client("broken-frame")
        self.refused(client.call("screenshot"), "ended")
        self.assertIsNone(client.desktop.helper)

    def test_idle_close(self):
        client = self.ready(idle_close=0.3)
        self.wait_for(lambda: client.seen()[-1].get("exit"))
        self.wait_for(lambda: client.desktop.helper is None)
        self.refused(client.call("press_key", keys="a"), "not active")

    def test_stop(self):
        client = self.ready()
        self.assertIn("stopped", client.call("stop")["content"][0]["text"])
        self.assertTrue(client.seen()[-1].get("exit"))
        self.assertIn("not active", client.call("stop")["content"][0]["text"])

    def test_stop_during_the_dialog(self):
        client = self.client("slow-start")
        first = client.begin("tools/call", name="screenshot", arguments={})
        self.wait_for(lambda: client.ops("start"))
        second = client.begin("tools/call", name="stop", arguments={})
        answers = {a["id"]: a["result"] for a in (client.answer(), client.answer())}
        self.assertTrue(answers[first]["isError"])
        self.assertFalse(answers[second]["isError"])

    def test_cancel_gets_no_answer_and_closes(self):
        client = self.client("slow-start")
        number = client.begin("tools/call", name="screenshot", arguments={})
        self.wait_for(lambda: client.ops("start"))
        client.send({"method": "notifications/cancelled", "params": {"requestId": number}})
        self.assertIn("result", client.ask("tools/list"))
        self.wait_for(lambda: client.desktop.helper is None and not client.server.calls)

    def test_end_of_input_closes_the_helper(self):
        client = self.ready()
        process = client.desktop.helper.process
        os.close(client.input)
        client.thread.join(10)
        self.assertEqual(process.poll(), 0)


class Actions(Base):
    def test_click_maps_and_moves_first(self):
        client = self.ready()
        result = client.call("click", x=720, y=450, button="right", count=2)
        self.assertFalse(result["isError"])
        self.assertIn("The screen changed", result["content"][0]["text"])
        self.assertIn("Pointer: 720, 450", result["content"][0]["text"])
        self.assertEqual(result["content"][1]["type"], "image")
        move, click = client.ops()
        self.assertEqual((move["op"], move["x"], move["y"]), ("move", 1060, 650))
        self.assertEqual((click["op"], click["x"], click["y"]), ("click", 1060, 650))
        self.assertEqual((click["button"], click["count"]), ("right", 2))

    def test_no_click_without_a_confirmed_move(self):
        client = self.ready("move-fails")
        self.refused(client.call("click", x=1, y=1), "could not confirm")
        self.assertEqual(client.ops("click"), [])

    def test_no_visible_change(self):
        client = self.ready("still")
        result = client.call("press_key", keys="escape")
        self.assertIn("No visible change", result["content"][0]["text"])
        self.assertEqual(result["content"][1]["type"], "image")

    def test_scroll_direction(self):
        client = self.ready()
        client.call("scroll", x=1, y=1, direction="down", steps=4)
        client.call("scroll", x=1, y=1, direction="up")
        self.assertEqual([m["steps"] for m in client.ops("scroll")], [4, -3])

    def test_type_in_parts(self):
        client = self.ready()
        client.call("type_text", text="é" * 250, submit=True)
        self.assertEqual("".join(m["text"] for m in client.ops("type")), "é" * 250 + "\n")
        self.assertEqual([len(m["text"]) for m in client.ops("type")], [100, 100, 51])

    def test_click_first(self):
        client = self.ready()
        client.call("type_text", text="a", x=720, y=450)
        client.call("press_key", keys="escape", x=720, y=450)
        ops = [m["op"] for m in client.ops()]
        self.assertEqual(ops, ["move", "click", "type", "move", "click", "press"])
        self.assertEqual((client.ops("click")[0]["x"], client.ops("click")[0]["y"]), (1060, 650))

    def test_click_first_needs_both_and_a_confirmed_move(self):
        client = self.ready("move-fails")
        self.refused(client.call("type_text", text="a", x=1), "both x and y")
        self.refused(client.call("type_text", text="a", x=1, y=1), "could not confirm")
        self.assertEqual(client.ops("type") + client.ops("click"), [])

    def test_text_the_layout_cannot_type(self):
        client = self.ready()
        self.refused(client.call("type_text", text="5 €"), "layout")
        self.assertEqual(client.ops(), [])

    def test_refused_while_the_user_is_active(self):
        for option in ("active", "mouse-moves"):
            client = self.ready(option)
            for name, arguments in (
                ("click", {"x": 1, "y": 1}),
                ("type_text", {"text": "a"}),
            ):
                self.refused(client.call(name, **arguments), "user is using")
            self.assertEqual(client.ops(), [])

    def test_short_activity_is_waited_out(self):
        client = self.ready("active-once")
        self.assertFalse(client.call("press_key", keys="a")["isError"])

    def test_settle_only_after_start(self):
        client = self.ready()
        client.call("click", x=1, y=1)
        client.call("press_key", keys="a")
        self.assertEqual(len(client.ops("settle")), 1)

    def test_bad_arguments_send_nothing(self):
        client = self.ready()
        for name, arguments, words in (
            ("click", {"x": 1, "y": 1, "count": 4}, "at most 3"),
            ("click", {"x": 1, "y": 1, "count": 0}, "at least 1"),
            ("click", {"x": True, "y": 1}, "type integer"),
            ("click", {"x": 1.5, "y": 1}, "type integer"),
            ("click", {"x": 1}, "y is missing"),
            ("click", {"x": 1, "y": 1, "button": "middle"}, "one of"),
            ("click", {"x": 1440, "y": 1}, "outside"),
            ("scroll", {"x": 1, "y": 1, "direction": "down", "steps": 11}, "at most 10"),
            ("type_text", {"text": "x" * 2001}, "longer than"),
            ("type_text", {"text": "a\n"}, "line break"),
            ("type_text", {"text": "a", "submit": "yes"}, "type boolean"),
            ("press_key", {"keys": "enter"}, "acts as Enter"),
            ("press_key", {"keys": "a", "extra": 1}, "Unknown argument"),
        ):
            with self.subTest(name=name, words=words):
                self.refused(client.call(name, **arguments), words)
        self.assertEqual(client.ops(), [])

    def test_errors_do_not_repeat_the_text(self):
        client = self.ready()
        for text in ("hunter2\n", "hunter2\x1b", "hunter2€"):
            self.assertNotIn("hunter2", json.dumps(client.call("type_text", text=text)))


class Protocol(Base):
    def test_modern(self):
        client = self.client()
        found = client.ask("server/discover")["result"]
        self.assertEqual(found["supportedVersions"], ["2026-07-28"])
        listed = client.ask("tools/list")["result"]
        for result in (found, listed):
            self.assertEqual(result["resultType"], "complete")
            self.assertEqual(result["cacheScope"], "public")
            self.assertIn("ttlMs", result)
            self.assertIn("io.modelcontextprotocol/serverInfo", result["_meta"])
        self.assertEqual(client.ask("ping")["error"]["code"], -32601)

    def test_legacy(self):
        client = self.client(legacy=True)
        self.assertEqual(client.ask("ping")["result"], {})
        self.assertEqual(set(client.ask("tools/list")["result"]), {"tools"})
        self.assertEqual(set(client.call("screenshot")), {"content", "isError"})
        for wanted, given in (("2025-06-18",) * 2, ("1999-01-01", "2025-11-25")):
            result = client.ask("initialize", protocolVersion=wanted)["result"]
            self.assertEqual(result["protocolVersion"], given)

    def test_version_errors(self):
        client = self.client()
        client.send({"id": "a", "method": "tools/list", "params": {}})
        self.assertEqual(client.answer()["error"]["code"], -32602)
        name = "io.modelcontextprotocol/protocolVersion"
        client.send({"id": "b", "method": "tools/list", "params": {"_meta": {name: "1900-01-01"}}})
        error = client.answer()["error"]
        self.assertEqual(error["code"], -32022)
        self.assertEqual(error["data"], {"supported": ["2026-07-28"], "requested": "1900-01-01"})
        client.send({"id": "c", "method": "tools/list", "params": {"_meta": {name: "2026-07-28"}}})
        self.assertEqual(client.answer()["error"]["code"], -32602)

    def test_bad_messages(self):
        client = self.client()
        client.raw(b"{nope\n\n")
        answer = client.answer()
        self.assertEqual(answer["error"]["code"], -32700)
        self.assertNotIn("id", answer)
        for line in (b"[]\n", b'{"id":1}\n', b'{"id":null,"method":"x"}\n',
                     b'{"id":true,"method":"x"}\n'):
            client.raw(line)
            self.assertEqual(client.answer()["error"]["code"], -32600)
        client.send({"method": "notifications/unknown"})
        self.assertEqual(client.ask("nothing/here")["error"]["code"], -32601)
        self.assertEqual(client.ask("tools/call", name="rm")["error"]["code"], -32602)

    def test_too_long_line_is_skipped(self):
        client = self.client()
        threading.Thread(target=client.raw, args=(b"x" * (3 << 20) + b"\n",)).start()
        self.assertEqual(client.answer()["error"]["code"], -32600)
        self.assertIn("result", client.ask("tools/list"))

    def test_annotations(self):
        notes = {tool["name"]: tool["annotations"] for tool in server.TOOLS}
        for name in ("click", "move", "scroll", "type_text", "press_key"):
            self.assertTrue(notes[name]["destructiveHint"])
        for name in ("screenshot", "stop"):
            self.assertFalse(notes[name]["destructiveHint"])
        # A first screenshot opens a session that can send input.
        self.assertFalse(any(note["readOnlyHint"] for note in notes.values()))


class Program(unittest.TestCase):
    """The real files, but only the parts that contact no portal."""

    def test_stdio(self):
        lines = b"".join(
            json.dumps({"jsonrpc": "2.0", "id": n, "method": m, "params": {"_meta": META}})
            .encode() + b"\n"
            for n, m in enumerate(("server/discover", "tools/list"))
        )
        done = subprocess.run(
            ["/usr/bin/python3", "-I", "-B", SERVER],
            input=lines, capture_output=True, timeout=20, cwd="/",
        )
        self.assertEqual((done.returncode, done.stderr), (0, b""))
        self.assertEqual([json.loads(x)["id"] for x in done.stdout.splitlines()], [0, 1])

    @unittest.skipUnless(os.environ.get("DBUS_SESSION_BUS_ADDRESS"), "needs a session bus")
    def test_real_helper_gets_ready_and_exits(self):
        helper = server.Helper(server.HELPER)
        self.assertTrue(helper.ready.wait(10))
        self.assertFalse(helper.dead.is_set())
        helper.close()
        self.assertEqual(helper.process.returncode, 0)

    def test_vendor_asks_every_time(self):
        with open(os.path.join(ROOT, "vendor", "gnome-portal.py")) as file:
            source = file.read()
        self.assertEqual(re.findall(r'"persist_mode": (.*),', source), ['V("u", ASK_EVERY_TIME)'])
        self.assertIn("\nASK_EVERY_TIME = 0\n", source)


class GreenPointer(unittest.TestCase):
    def test_colors(self):
        self.assertEqual(green.tint(0), 0)
        self.assertEqual(green.tint(0xFF000000), 0xFF00C83C)
        self.assertEqual(green.tint(0xFFFFFFFF), 0xFFFFFFFF)
        self.assertEqual(green.tint(0x80808080), 0x80808080)

    def test_only_pixels_change(self):
        head = struct.pack("<4s3I", b"Xcur", 16, 0x10000, 1)
        entry = struct.pack("<3I", green.IMAGE, 24, 28)
        chunk = struct.pack("<9I", 36, green.IMAGE, 24, 1, 2, 1, 1, 0, 50)
        data = head + entry + chunk + struct.pack("<2I", 0xFF000000, 0)
        new = green.recolor(data, {})
        self.assertEqual(new[:-8], data[:-8])
        self.assertEqual(struct.unpack("<2I", new[-8:]), (0xFF00C83C, 0))
        self.assertIsNone(green.recolor(b"text", {}))

    def test_setting_is_put_back(self):
        """Uses settings in memory, so the real pointer does not change."""
        code = """
import importlib.util, os, sys
spec = importlib.util.spec_from_file_location("helper", sys.argv[1])
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)
os.makedirs(os.path.expanduser("~/.local/share/icons/%s/cursors" % helper.GREEN))
helper.GREEN_TIME = 50
for own in (None, "Mine", helper.GREEN):
    settings = helper.Gio.Settings.new(helper.INTERFACE)
    settings.reset("cursor-theme")
    if own:
        settings.set_string("cursor-theme", own)
    mark = helper.Mark()
    before = settings.get_string("cursor-theme")
    assert before != helper.GREEN
    mark.show(); mark.show()
    assert settings.get_string("cursor-theme") == helper.GREEN
    loop = helper.GLib.MainLoop()
    helper.GLib.timeout_add(200, loop.quit)
    loop.run()
    assert settings.get_string("cursor-theme") == before
    assert (settings.get_user_value("cursor-theme") is None) == (own != "Mine")
    mark.show(); mark.hide()
    assert settings.get_string("cursor-theme") == before
print("fine")
"""
        with tempfile.TemporaryDirectory() as home:
            env = {**os.environ, "HOME": home, "GSETTINGS_BACKEND": "memory"}
            helper = os.path.join(ROOT, "vendor", "gnome-portal.py")
            done = subprocess.run(
                ["/usr/bin/python3", "-B", "-c", code, helper],
                env=env, capture_output=True, text=True, timeout=20,
            )
        self.assertEqual(done.stdout, "fine\n", done.stderr)


if __name__ == "__main__":
    unittest.main()
