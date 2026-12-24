"""A stand-in for vendor/gnome-portal.py. It touches no desktop.

Usage: fake_helper.py LOG [OPTION...]. It writes each command it gets to LOG and
keeps the real rule that a click needs a confirmed move to the same place.
"""

import json
import os
import sys
import time

log, options = open(sys.argv[1], "a", buffering=1), sys.argv[2:]
out = sys.stdout.buffer
WIDTH, HEIGHT = 1920, 1200
shade, confirmed, pointer, asked = 0, None, [500, 500], 0


def emit(message, payload=b""):
    if payload:
        message["bytes"] = len(payload)
    out.write(json.dumps(message).encode() + b"\n" + payload)
    out.flush()


log.write(json.dumps({"env": sorted(os.environ), "pid": os.getpid()}) + "\n")
emit({"event": "ready"})
for line in sys.stdin:
    message = json.loads(line)
    log.write(json.dumps(message) + "\n")
    reply, payload, op = {"id": message["id"]}, b"", message["op"]
    if op == "start":
        if "decline" in options:
            emit({**reply, "error": "Screen sharing was declined."})
            continue
        if "slow-start" in options:
            time.sleep(30)
        emit({"event": "token", "token": "secret-token"})
        reply["monitor"] = {
            "positioned": True, "x": 100, "y": 50, "width": WIDTH, "height": HEIGHT
        }
    elif op == "frame":
        if "broken-frame" in options:
            out.write(json.dumps({**reply, "bytes": -5}).encode() + b"\n")
            out.flush()
            continue
        # Pure blue in BGRX with a zero fourth byte. "shade" makes it change.
        payload = bytes((255, shade, 0, 0)) * (WIDTH * HEIGHT)
        reply.update(width=WIDTH, height=HEIGHT, format="BGRA")
    elif op == "pointer":
        asked += 1
        active = "active" in options or ("active-once" in options and asked in (2, 3))
        if "mouse-moves" in options:
            pointer[0] += 10
        reply.update(x=pointer[0], y=pointer[1], active=active)
    elif op == "move":
        confirmed = None
        if "move-fails" in options:
            reply["error"] = "Paused. GNOME could not confirm the pointer position."
        else:
            confirmed = pointer = [message["x"], message["y"]]
    elif op == "click":
        if confirmed != [message["x"], message["y"]]:
            reply["error"] = "Paused. The pointer moved off target."
        elif "close-on-click" in options:
            emit({"event": "closed"})
            break
        else:
            shade ^= 200
    elif op == "typable":
        reply["typable"] = "\u20ac" not in message["text"]
    elif op in ("type", "press", "scroll"):
        if "still" not in options:
            shade ^= 200
    emit(reply, payload)
log.write(json.dumps({"exit": True}) + "\n")
