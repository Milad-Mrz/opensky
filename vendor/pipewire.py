"""The screen GNOME shares, read straight from PipeWire.

GStreamer's PipeWire plugin loses the pointer. Before 1.6 it never passes the
position on. Since 1.4 it also drops every update without a picture, and that's all
GNOME sends when the graphics card draws the pointer over a still screen.

This needs only the PipeWire library, which GNOME itself uses to share a screen. The
structures and numbers below are its public interface, from the spa and pipewire
headers.
"""

import ctypes
import struct
import time

# Types of value
ID, INT, RECTANGLE, FRACTION, OBJECT, CHOICE = 3, 4, 10, 11, 15, 19
# Ways to offer several
RANGE, ENUM, FLAGS = 1, 3, 4
# Objects and what they are for
FORMAT_OBJECT, BUFFERS_OBJECT, META_OBJECT = 0x40003, 0x40004, 0x40005
ENUM_FORMAT, FORMAT, BUFFERS, META = 3, 4, 5, 6
# Fields of a format
MEDIA_TYPE, MEDIA_SUBTYPE = 1, 2
VIDEO_FORMAT, VIDEO_SIZE, FRAMERATE, MAX_FRAMERATE = 0x20001, 0x20003, 0x20004, 0x20005
VIDEO, RAW, BGRX, BGRA = 2, 1, 8, 12
# Fields of the buffers and what comes with them
DATA_TYPE, MEMORY, MEMORY_FILE = 6, 1, 2
META_TYPE, META_SIZE, CURSOR = 1, 2, 5
CORRUPTED = 1
# Streams
FAILED, UNCONNECTED, STREAMING = -1, 0, 3
AUTOCONNECT, MAP_BUFFERS, DONT_RECONNECT = 1 << 0, 1 << 2, 1 << 7
PROBLEM = "GNOME didn't share the screen. Try again."


def value(kind, body):
    """One value the way PipeWire writes it, padded to eight bytes."""
    return struct.pack("=II", len(body), kind) + body + bytes(-len(body) % 8)


def number(n, kind=INT):
    return value(kind, struct.pack("=I", n))


def pair(kind, a, b):
    return value(kind, struct.pack("=II", a, b))


def choice(how, *values):
    """Several values of one type. The first is the preferred one."""
    size, kind = struct.unpack_from("=II", values[0])
    bodies = b"".join(v[8 : 8 + size] for v in values)
    return value(CHOICE, struct.pack("=IIII", how, 0, size, kind) + bodies)


def table(kind, purpose, fields):
    body = b"".join(struct.pack("=II", key, 0) + v for key, v in fields.items())
    return value(OBJECT, struct.pack("=II", kind, purpose) + body)


def read_table(address):
    """The fields of a table PipeWire handed over, without their headers."""
    (size,) = struct.unpack("=I", ctypes.string_at(address, 4))
    body = ctypes.string_at(address + 8, size)
    fields, at = {}, 8
    while at + 16 <= size:
        key, _flags, length, kind = struct.unpack_from("=IIII", body, at)
        at += 16
        first, size_of = at, length
        if kind == CHOICE:
            # The agreed value comes first, after a header of its own.
            first, (size_of,) = at + 16, struct.unpack_from("=I", body, at + 8)
        fields[key] = body[first : first + size_of]
        at += length + -length % 8
    return fields


class Cursor(ctypes.Structure):
    _fields_ = [
        ("id", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("x", ctypes.c_int32),
        ("y", ctypes.c_int32),
        ("hotspot_x", ctypes.c_int32),
        ("hotspot_y", ctypes.c_int32),
        ("bitmap_offset", ctypes.c_uint32),
    ]


class Meta(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_uint32),
        ("size", ctypes.c_uint32),
        ("data", ctypes.c_void_p),
    ]


class Chunk(ctypes.Structure):
    _fields_ = [
        ("offset", ctypes.c_uint32),
        ("size", ctypes.c_uint32),
        ("stride", ctypes.c_int32),
        ("flags", ctypes.c_int32),
    ]


class Data(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("fd", ctypes.c_int64),
        ("mapoffset", ctypes.c_uint32),
        ("maxsize", ctypes.c_uint32),
        ("data", ctypes.c_void_p),
        ("chunk", ctypes.POINTER(Chunk)),
    ]


class Contents(ctypes.Structure):
    _fields_ = [
        ("n_metas", ctypes.c_uint32),
        ("n_datas", ctypes.c_uint32),
        ("metas", ctypes.POINTER(Meta)),
        ("datas", ctypes.POINTER(Data)),
    ]


class Buffer(ctypes.Structure):
    # Later fields depend on the version, and Opensky needs none of them.
    _fields_ = [("contents", ctypes.POINTER(Contents))]


CHANGED = ctypes.CFUNCTYPE(
    None, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_char_p
)
PARAM = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p)
PROCESS = ctypes.CFUNCTYPE(None, ctypes.c_void_p)


class Events(ctypes.Structure):
    _fields_ = [
        ("version", ctypes.c_uint32),
        ("destroy", ctypes.c_void_p),
        ("state_changed", CHANGED),
        ("control_info", ctypes.c_void_p),
        ("io_changed", ctypes.c_void_p),
        ("param_changed", PARAM),
        ("add_buffer", ctypes.c_void_p),
        ("remove_buffer", ctypes.c_void_p),
        ("process", PROCESS),
        ("drained", ctypes.c_void_p),
    ]


def library():
    pipewire = ctypes.CDLL("libpipewire-0.3.so.0")
    pointer, integer, count = ctypes.c_void_p, ctypes.c_int, ctypes.c_uint32
    text, size, buffer = ctypes.c_char_p, ctypes.c_size_t, ctypes.POINTER(Buffer)
    for name, result, *args in (
        ("pw_init", None, pointer, pointer),
        ("pw_thread_loop_new", pointer, text, pointer),
        ("pw_thread_loop_get_loop", pointer, pointer),
        ("pw_thread_loop_start", integer, pointer),
        ("pw_thread_loop_stop", None, pointer),
        ("pw_thread_loop_destroy", None, pointer),
        ("pw_thread_loop_lock", None, pointer),
        ("pw_thread_loop_unlock", None, pointer),
        ("pw_context_new", pointer, pointer, pointer, size),
        ("pw_context_destroy", None, pointer),
        ("pw_context_connect_fd", pointer, pointer, integer, pointer, size),
        ("pw_properties_new_string", pointer, text),
        ("pw_stream_new", pointer, pointer, text, pointer),
        ("pw_stream_add_listener", None, pointer, pointer, pointer, pointer),
        (
            "pw_stream_connect",
            integer,
            pointer,
            integer,
            count,
            integer,
            pointer,
            count,
        ),
        ("pw_stream_update_params", integer, pointer, pointer, count),
        ("pw_stream_set_active", integer, pointer, ctypes.c_bool),
        ("pw_stream_dequeue_buffer", buffer, pointer),
        ("pw_stream_queue_buffer", integer, pointer, buffer),
    ):
        function = getattr(pipewire, name)
        function.restype, function.argtypes = result, args
    return pipewire


def pointers(values):
    """Addresses of some values. They only have to last for one call."""
    kept = [ctypes.create_string_buffer(v, len(v)) for v in values]
    array = (ctypes.c_void_p * len(kept))(*map(ctypes.addressof, kept))
    array.kept = kept
    return array


def formats():
    """Pixels Opensky can read, in any size and at most 30 times a second."""
    kinds = (number(n, ID) for n in (BGRX, BGRX, BGRA))
    sizes = ((1920, 1080), (1, 1), (16384, 16384))
    rates = ((0, 1), (0, 1), (1000, 1))
    limits = ((30, 1), (1, 1), (30, 1))
    fields = {
        MEDIA_TYPE: number(VIDEO, ID),
        MEDIA_SUBTYPE: number(RAW, ID),
        VIDEO_FORMAT: choice(ENUM, *kinds),
        VIDEO_SIZE: choice(RANGE, *(pair(RECTANGLE, *size) for size in sizes)),
        FRAMERATE: choice(RANGE, *(pair(FRACTION, *rate) for rate in rates)),
        MAX_FRAMERATE: choice(RANGE, *(pair(FRACTION, *rate) for rate in limits)),
    }
    return [table(FORMAT_OBJECT, ENUM_FORMAT, fields)]


def needs():
    """Memory Opensky can read, and the pointer's place with each update."""
    memory = choice(FLAGS, number(1 << MEMORY | 1 << MEMORY_FILE))
    # GNOME adds a picture of the pointer. Leave room for it or there's no place.
    room = (
        number(ctypes.sizeof(Cursor) + 20 + side * side * 4) for side in (64, 1, 1024)
    )
    cursor = {META_TYPE: number(CURSOR, ID), META_SIZE: choice(RANGE, *room)}
    return [
        table(BUFFERS_OBJECT, BUFFERS, {DATA_TYPE: memory}),
        table(META_OBJECT, META, cursor),
    ]


def shows(contents):
    """Whether an update has a picture, or only says where the pointer is."""
    if not contents.n_datas or not contents.datas[0].data:
        return False
    chunk = contents.datas[0].chunk.contents
    return chunk.size > 0 and not chunk.flags & CORRUPTED


def pointed(contents):
    """Where the pointer is in the picture, or None if it isn't over this screen."""
    for meta in contents.metas[: contents.n_metas]:
        if meta.type == CURSOR and meta.data and meta.size >= ctypes.sizeof(Cursor):
            cursor = Cursor.from_address(meta.data)
            return (cursor.x, cursor.y) if cursor.id else None
    return None


class Picture:
    def __init__(self, width, height, stride, pixels):
        self.width, self.height = width, height
        self.stride, self.pixels = stride, pixels


class Stream:
    """Calls receive(picture, size, point, time) for each update from GNOME.

    The picture is None if only the pointer moved. PipeWire calls from a thread of
    its own.
    """

    def __init__(self, fd, node, receive, ended, pipewire=None):
        self.receive, self.ended = receive, ended
        self.size = None
        self.streamed = False
        self.pipewire = pw = pipewire or library()
        pw.pw_init(None, None)
        self.loop = pw.pw_thread_loop_new(b"opensky", None)
        loop = pw.pw_thread_loop_get_loop(self.loop)
        self.context = pw.pw_context_new(loop, None, 0)
        # From here on the connection owns the descriptor.
        core = self.context and pw.pw_context_connect_fd(self.context, fd, None, 0)
        if not core:
            raise RuntimeError(PROBLEM)
        about = b"media.type=Video media.category=Capture media.role=Screen"
        self.stream = pw.pw_stream_new(
            core, b"opensky", pw.pw_properties_new_string(about)
        )
        # PipeWire keeps the addresses of these, so keep them alive.
        self.events = Events(
            state_changed=CHANGED(self.changed),
            param_changed=PARAM(self.agreed),
            process=PROCESS(self.process),
        )
        self.hook = (ctypes.c_void_p * 8)()
        pw.pw_stream_add_listener(
            self.stream, self.hook, ctypes.addressof(self.events), None
        )
        # If the screen goes away, never move on to another source like a camera.
        flags = AUTOCONNECT | MAP_BUFFERS | DONT_RECONNECT
        offer = pointers(formats())
        if pw.pw_stream_connect(self.stream, 0, node, flags, offer, len(offer)) < 0:
            raise RuntimeError(PROBLEM)
        pw.pw_thread_loop_start(self.loop)

    def changed(self, _data, _old, state, _error):
        if state == STREAMING:
            self.streamed = True
        elif state == FAILED or (state == UNCONNECTED and self.streamed):
            self.ended()

    def agreed(self, _data, purpose, address):
        if purpose != FORMAT or not address:
            return
        self.size = struct.unpack("=II", read_table(address)[VIDEO_SIZE])
        wanted = pointers(needs())
        self.pipewire.pw_stream_update_params(self.stream, wanted, len(wanted))

    def process(self, _data):
        """Take everything that is waiting, and copy only the newest picture."""
        pw, newest, updated, point = self.pipewire, None, False, None
        while True:
            buffer = pw.pw_stream_dequeue_buffer(self.stream)
            if not buffer:
                break
            contents = buffer.contents.contents.contents
            updated, point = True, pointed(contents)
            if shows(contents):
                buffer, newest = newest, buffer
            if buffer:
                pw.pw_stream_queue_buffer(self.stream, buffer)
        picture = None
        if newest:
            picture = self.copy(newest.contents.contents.contents.datas[0])
            pw.pw_stream_queue_buffer(self.stream, newest)
        if updated and self.size:
            self.receive(picture, self.size, point, time.monotonic())

    def copy(self, data):
        chunk = data.chunk.contents
        offset = min(chunk.offset, data.maxsize)
        size = min(chunk.size, data.maxsize - offset)
        pixels = ctypes.string_at(data.data + offset, size)
        return Picture(*self.size, chunk.stride, pixels)

    def refresh(self):
        """Have GNOME draw the whole screen again, with the pointer's place."""
        if not self.loop or not self.streamed:
            return
        pw = self.pipewire
        pw.pw_thread_loop_lock(self.loop)
        pw.pw_stream_set_active(self.stream, False)
        pw.pw_stream_set_active(self.stream, True)
        pw.pw_thread_loop_unlock(self.loop)

    def close(self):
        # Nothing may call back while Python shuts down.
        loop, self.loop = self.loop, None
        self.ended = lambda: None
        self.pipewire.pw_thread_loop_stop(loop)
        # This takes the connection and the stream with it.
        self.pipewire.pw_context_destroy(self.context)
        self.pipewire.pw_thread_loop_destroy(loop)
