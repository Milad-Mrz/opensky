#!/usr/bin/python3
"""Make a green copy of an installed pointer theme, in ~/.local/share/icons.

Usage: make_green_pointer.py [THEME]. The default is the active pointer theme.
The helper shows the copy while it sends input. Delete the folder to remove it.
"""

import os
import shutil
import struct
import sys

NAME = "desktop-control-green"
GREEN = (0, 200, 60)
IMAGE = 0xFFFD0002
ICONS = (os.path.expanduser("~/.local/share/icons"), "/usr/share/icons")


def tint(pixel):
    """Dark parts turn green and light parts stay light. Alpha is premultiplied."""
    alpha = pixel >> 24
    if not alpha:
        return pixel
    light = min(1, max(pixel >> 16 & 255, pixel >> 8 & 255, pixel & 255) / alpha)
    red, green, blue = (
        round((part * (1 - light) + 255 * light) * alpha / 255) for part in GREEN
    )
    return alpha << 24 | red << 16 | green << 8 | blue


def recolor(data, seen):
    """Return an Xcursor file with new colors, or None if it is something else."""
    if data[:4] != b"Xcur":
        return None
    out = bytearray(data)
    header, _version, count = struct.unpack_from("<III", data, 4)
    for entry in range(count):
        kind, _size, at = struct.unpack_from("<III", data, header + entry * 12)
        if kind != IMAGE:
            continue
        start = at + struct.unpack_from("<I", data, at)[0]
        width, height = struct.unpack_from("<II", data, at + 16)
        pixels = struct.unpack_from("<%dI" % (width * height), data, start)
        for pixel in set(pixels) - seen.keys():
            seen[pixel] = tint(pixel)
        struct.pack_into("<%dI" % len(pixels), out, start, *map(seen.get, pixels))
    return bytes(out)


def make(source, target, base):
    """Build the theme next to the target first, so a failure leaves no half theme."""
    new, seen = target + ".new", {}
    shutil.rmtree(new, ignore_errors=True)
    os.makedirs(os.path.join(new, "cursors"))
    for entry in os.scandir(source):
        path = os.path.join(new, "cursors", entry.name)
        if entry.name.endswith((".cur", ".ani")):
            continue  # For Windows.
        if entry.is_symlink():
            os.symlink(os.path.basename(os.readlink(entry.path)), path)
        elif entry.is_file():
            with open(entry.path, "rb") as file:
                data = recolor(file.read(), seen)
            if data:
                with open(path, "wb") as file:
                    file.write(data)
    with open(os.path.join(new, "index.theme"), "w") as file:
        file.write("[Icon Theme]\nName=%s\nInherits=%s\n" % (NAME, base))
    shutil.rmtree(target, ignore_errors=True)
    os.rename(new, target)


def main():
    if len(sys.argv) > 1:
        base = sys.argv[1]
    else:
        from gi.repository import Gio

        base = Gio.Settings.new("org.gnome.desktop.interface").get_string("cursor-theme")
    if base == NAME or os.path.basename(base) != base:
        sys.exit("Give the name of another installed pointer theme.")
    for folder in ICONS:
        source = os.path.join(folder, base, "cursors")
        if os.path.isdir(source):
            target = os.path.join(ICONS[0], NAME)
            make(source, target, base)
            print("Made %s from %s." % (target, base))
            return
    sys.exit("The pointer theme %s was not found." % base)


if __name__ == "__main__":
    main()
