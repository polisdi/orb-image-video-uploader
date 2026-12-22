#!/usr/bin/env python3
"""
orb_upload.py - upload images/videos to a UM-ER-04 "Orb" display, delete
files, and send it text commands.

Protocol reverse-engineered from Android-app captures
(device 192.168.169.1, TCP 10023).

Frame (integers little-endian):
    0   4  b"PCCC"
    4   2  b"\\x00\\x01"   protocol version
    6   2  cmd     u16
    8   4  length  u32   whole frame incl. header
    12  2  seq     u16   1, 2, 3 ... per TCP connection
    14  2  crc     u16   CRC-16/XMODEM of the frame with this field = 0
    16  .. payload

Commands:
    3  FILE_START  u16 name_len | name | u32 size | u32 0 | u16 type | u32 crc32
                     type 1 = JPEG image (image_YYYYMMDDHHMMSSmmm.jpg)
                     type 4 = MP4 video  (video_YYYYMMDDHHMMSSmmm.mp4)
                   reply: u32 status (1 = ok) | u32 max_chunk (6144)
    5  FILE_DATA   u32 1 | u32 chunk_index | u32 chunk_len | data   (reply: empty)
    7  RESPONSE    u16 acked_cmd | u16 extra_len | extra
    9  DELETE      u16 name_len | name | 6 zero bytes   ("all" = delete everything)
                   reply: 8 bytes (meaning unknown)
    10 TEXT_CMD    char[256] zero-padded | u16 len | text
                     known: "battery show", "brightness +", "brightness -",
                            "volume +", "volume -", "mode switch", "loop mode"
                     reply: u32 (meaning unclear). An unknown command makes the
                     Orb close the connection instead of replying.

The app opens one TCP connection per operation and waits for each ack.
After the last data ack it keeps the socket open for a moment; closing at
once makes the Orb show a red error triangle and drop the file.

What the Orb accepts (enforced by this script):
    JPEG, 480x480, baseline
    MP4,  H.264 video 480x480 (+ optional MP3 audio), <= 200 s
Anything else is converted (centre-cropped to 480x480) unless --raw is used;
--raw files that don't meet the rules are refused.

Usage:
    python3 orb_upload.py upload photo.png clip.mov ...
    python3 orb_upload.py upload long.mp4 --trim      # cut videos to 200 s
    python3 orb_upload.py delete-all
    python3 orb_upload.py delete video_20261218111624489.mp4
    python3 orb_upload.py volume up 3                 # also: volume down N
    python3 orb_upload.py brightness down 2           # also: brightness up N
    python3 orb_upload.py cmd "battery show"          # any raw text command
    python3 orb_upload.py check file.jpg file.mp4     # validate only
    python3 orb_upload.py check --out usb/ clip.mov   # convert and save (USB mode)
    python3 orb_upload.py selftest
Needs Pillow for images and ffmpeg/ffprobe for videos.
"""
import argparse
import datetime
import io
import json
import math
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import zlib

HOST = "192.168.169.1"
PORT = 10023
MAGIC = b"PCCC"
VERSION = b"\x00\x01"
HDR = struct.Struct("<4s2sHIHH")  # 16 bytes

CMD_FILE_START = 3
CMD_FILE_DATA = 5
CMD_RESPONSE = 7
CMD_DELETE = 9
CMD_TEXT = 10

TYPE_IMAGE = 1
TYPE_VIDEO = 4

SIZE = 480
MAX_VIDEO_SEC = 200
DEFAULT_CHUNK = 0x1800

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".bmp", ".gif", ".webp", ".tif", ".tiff", ".heic"}
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm", ".3gp"}


class ProtocolError(Exception):
    pass


class MediaError(Exception):
    pass


# ================================================================ framing

def crc16_xmodem(data: bytes) -> int:
    crc = 0
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else (crc << 1)
            crc &= 0xFFFF
    return crc


def build_frame(cmd: int, seq: int, payload: bytes) -> bytes:
    raw = HDR.pack(MAGIC, VERSION, cmd, HDR.size + len(payload), seq, 0) + payload
    return raw[:14] + struct.pack("<H", crc16_xmodem(raw)) + raw[16:]


def parse_frame(frame: bytes):
    magic, _ver, cmd, length, seq, crc = HDR.unpack_from(frame)
    if magic != MAGIC:
        raise ProtocolError(f"bad magic {frame[:4]!r}")
    calc = crc16_xmodem(frame[:14] + b"\0\0" + frame[16:])
    if calc != crc:
        raise ProtocolError(f"bad CRC: got {crc:#06x}, expected {calc:#06x}")
    return cmd, seq, frame[16:length]


class OrbConnection:
    def __init__(self, host=HOST, port=PORT, timeout=10.0, verbose=False):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.seq = 0
        self.verbose = verbose

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        try:
            self.sock.close()
        except OSError:
            pass

    def _recv_exact(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("device closed the connection")
            buf += chunk
        return buf

    def send(self, cmd: int, payload: bytes):
        self.seq += 1
        frame = build_frame(cmd, self.seq, payload)
        if self.verbose:
            print(f"  -> cmd={cmd} seq={self.seq} len={len(frame)}")
        self.sock.sendall(frame)

    def recv(self):
        head = self._recv_exact(HDR.size)
        length = struct.unpack_from("<I", head, 8)[0]
        cmd, seq, payload = parse_frame(head + self._recv_exact(length - HDR.size))
        if self.verbose:
            print(f"  <- cmd={cmd} seq={seq} payload={payload.hex()}")
        return cmd, seq, payload

    def request(self, cmd: int, payload: bytes) -> bytes:
        self.send(cmd, payload)
        rcmd, rseq, rp = self.recv()
        if rcmd != CMD_RESPONSE or len(rp) < 4:
            raise ProtocolError(f"unexpected reply cmd={rcmd} payload={rp.hex()}")
        acked, extra_len = struct.unpack_from("<HH", rp)
        if acked != cmd:
            raise ProtocolError(f"reply acks cmd {acked}, expected {cmd}")
        if rseq != self.seq:
            print(f"warning: reply seq {rseq} != sent seq {self.seq}", file=sys.stderr)
        return rp[4:4 + extra_len]

    def linger(self, seconds: float):
        """Keep the socket open; log anything the device still sends."""
        end = time.time() + seconds
        self.sock.settimeout(0.1)
        while time.time() < end:
            try:
                extra = self.sock.recv(4096)
                if not extra:
                    break
                print(f"  <- extra after upload: {extra.hex()}")
            except socket.timeout:
                pass


# ================================================================ payloads

def text_payload(text: str) -> bytes:
    t = text.encode("utf-8")
    if len(t) > 255:
        raise ValueError("command too long")
    return t.ljust(256, b"\0") + struct.pack("<H", len(t)) + t


def file_start_payload(name: str, data: bytes, ftype: int) -> bytes:
    n = name.encode("utf-8")
    return (struct.pack("<H", len(n)) + n
            + struct.pack("<IIHI", len(data), 0, ftype, zlib.crc32(data) & 0xFFFFFFFF))


def file_data_payload(index: int, chunk: bytes) -> bytes:
    return struct.pack("<III", 1, index, len(chunk)) + chunk


def delete_payload(name: str) -> bytes:
    n = name.encode("utf-8")
    return struct.pack("<H", len(n)) + n + b"\0" * 6


def make_name(ftype: int) -> str:
    now = datetime.datetime.now()
    stamp = f"{now:%Y%m%d%H%M%S}{now.microsecond // 1000:03d}"
    return f"image_{stamp}.jpg" if ftype == TYPE_IMAGE else f"video_{stamp}.mp4"


# ================================================================ images

def jpeg_markers(jpeg: bytes):
    if jpeg[:2] != b"\xff\xd8":
        raise MediaError("not a JPEG (no SOI marker)")
    i, segs = 2, []
    while i + 4 <= len(jpeg):
        if jpeg[i] != 0xFF:
            raise MediaError("corrupt JPEG marker stream")
        m = jpeg[i + 1]
        if m == 0xDA:
            return segs, jpeg[i:]
        ln = struct.unpack(">H", jpeg[i + 2:i + 4])[0]
        segs.append((m, jpeg[i + 4:i + 2 + ln]))
        i += 2 + ln
    raise MediaError("JPEG has no image data (no SOS marker)")


def merge_tables(jpeg: bytes) -> bytes:
    """One DQT + one DHT marker, the way the Android app's encoder writes them."""
    segs, rest = jpeg_markers(jpeg)
    dqt = b"".join(p for m, p in segs if m == 0xDB)
    dht = b"".join(p for m, p in segs if m == 0xC4)
    out, done_q, done_h = [b"\xff\xd8"], False, False
    for m, p in segs:
        if m == 0xDB:
            if not done_q:
                out.append(b"\xff\xdb" + struct.pack(">H", len(dqt) + 2) + dqt)
                done_q = True
        elif m == 0xC4:
            if not done_h:
                out.append(b"\xff\xc4" + struct.pack(">H", len(dht) + 2) + dht)
                done_h = True
        else:
            out.append(bytes([0xFF, m]) + struct.pack(">H", len(p) + 2) + p)
    return b"".join(out) + rest


def convert_image(path: str, quality=90, fit="cover") -> bytes:
    from PIL import Image, ImageOps
    try:
        img = Image.open(path)
        img.seek(0)                       # first frame of GIF/WebP
        img = ImageOps.exif_transpose(img)
    except Exception as e:
        raise MediaError(f"cannot read image: {e}")
    if img.mode in ("RGBA", "LA", "P", "PA"):
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, (0, 0, 0))
        bg.paste(img, mask=img.split()[-1])
        img = bg
    else:
        img = img.convert("RGB")
    if fit == "cover":
        img = ImageOps.fit(img, (SIZE, SIZE), Image.LANCZOS)
    else:
        img = ImageOps.pad(img, (SIZE, SIZE), Image.LANCZOS, color=(0, 0, 0))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=quality, progressive=False, optimize=False,
             subsampling="4:2:0")
    return merge_tables(out.getvalue())


def check_jpeg(data: bytes):
    """Raise MediaError unless data is a baseline 480x480 JPEG."""
    segs, _ = jpeg_markers(data)
    sof = [(m, p) for m, p in segs if 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC)]
    if not sof:
        raise MediaError("JPEG has no frame header")
    m, p = sof[0]
    if m != 0xC0:
        raise MediaError(f"JPEG is not baseline (SOF{m - 0xC0}); "
                         "progressive/lossless JPEGs are refused")
    h, w = struct.unpack_from(">HH", p, 1)
    if (w, h) != (SIZE, SIZE):
        raise MediaError(f"JPEG is {w}x{h}, must be {SIZE}x{SIZE}")


# ================================================================ videos

def need_ffmpeg():
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            raise MediaError(f"{tool} not found; install ffmpeg to handle videos")


def probe(path: str) -> dict:
    need_ffmpeg()
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json",
         "-show_format", "-show_streams", path],
        capture_output=True, text=True)
    if r.returncode != 0:
        raise MediaError(f"ffprobe cannot read {path}: {r.stderr.strip()}")
    return json.loads(r.stdout)


def video_info(path: str) -> dict:
    info = probe(path)
    v = [s for s in info["streams"] if s.get("codec_type") == "video"
         and not s.get("disposition", {}).get("attached_pic")]
    a = [s for s in info["streams"] if s.get("codec_type") == "audio"]
    if not v:
        raise MediaError("no video stream")
    dur = float(info["format"].get("duration") or v[0].get("duration") or 0)
    return {"format": info["format"].get("format_name", ""),
            "vcodec": v[0].get("codec_name"), "w": v[0].get("width"),
            "h": v[0].get("height"), "acodecs": [s.get("codec_name") for s in a],
            "duration": dur, "nstreams_v": len(v)}


def check_video_file(path: str):
    """Raise MediaError unless path is MP4/H.264 480x480, MP3 or no audio, <=200 s."""
    i = video_info(path)
    problems = []
    if "mp4" not in i["format"]:
        problems.append(f"container is {i['format']}, must be MP4")
    if i["vcodec"] != "h264":
        problems.append(f"video codec is {i['vcodec']}, must be H.264")
    if (i["w"], i["h"]) != (SIZE, SIZE):
        problems.append(f"video is {i['w']}x{i['h']}, must be {SIZE}x{SIZE}")
    if i["nstreams_v"] != 1:
        problems.append(f"{i['nstreams_v']} video streams, must be 1")
    bad_audio = [c for c in i["acodecs"] if c != "mp3"]
    if bad_audio:
        problems.append(f"audio codec {bad_audio[0]}, must be MP3 or none")
    if len(i["acodecs"]) > 1:
        problems.append("more than one audio stream")
    if i["duration"] > MAX_VIDEO_SEC + 0.05:
        problems.append(f"video is {i['duration']:.1f} s, max {MAX_VIDEO_SEC} s")
    if problems:
        raise MediaError("; ".join(problems))
    return i


def convert_video(path: str, trim=False, fit="cover", crf=26, fps=24) -> bytes:
    """Re-encode like the app: H.264 Main, CRF 26, 24 fps, 480x480, whole seconds.
    Audio, if any, becomes MP3."""
    i = video_info(path)
    dur = i["duration"]
    if dur > MAX_VIDEO_SEC and not trim:
        raise MediaError(f"video is {dur:.1f} s, longer than {MAX_VIDEO_SEC} s "
                         "(use --trim to cut it)")
    out_dur = min(dur, MAX_VIDEO_SEC)
    if out_dur >= 1:
        out_dur = math.floor(out_dur)     # the app cuts to whole seconds
    if fit == "cover":
        vf = (f"scale={SIZE}:{SIZE}:force_original_aspect_ratio=increase,"
              f"crop={SIZE}:{SIZE},setsar=1,fps={fps}")
    else:
        vf = (f"scale={SIZE}:{SIZE}:force_original_aspect_ratio=decrease,"
              f"pad={SIZE}:{SIZE}:(ow-iw)/2:(oh-ih)/2:black,setsar=1,fps={fps}")
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "out.mp4")
        cmd = ["ffmpeg", "-v", "error", "-y", "-i", path, "-t", str(out_dur),
               "-map", "0:v:0", "-vf", vf,
               "-c:v", "libx264", "-preset", "slower", "-crf", str(crf),
               "-profile:v", "main", "-level", "3.0", "-pix_fmt", "yuv420p",
               "-g", str(fps * 2), "-map_metadata", "-1"]
        if i["acodecs"]:
            cmd += ["-map", "0:a:0", "-c:a", "libmp3lame", "-b:a", "128k", "-ar", "44100"]
        else:
            cmd += ["-an"]
        cmd += ["-f", "mp4", out]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            raise MediaError(f"ffmpeg failed: {r.stderr.strip()[-500:]}")
        check_video_file(out)
        return open(out, "rb").read()


# ================================================================ dispatch

def kind_of(path: str) -> int:
    ext = os.path.splitext(path)[1].lower()
    with open(path, "rb") as f:
        head = f.read(12)
    if head[:3] == b"\xff\xd8\xff" or ext in IMAGE_EXT:
        return TYPE_IMAGE
    if head[4:8] == b"ftyp" or ext in VIDEO_EXT:
        return TYPE_VIDEO
    raise MediaError("unknown file type (expected an image or a video)")


def prepare(path: str, raw=False, trim=False, fit="cover", quality=90):
    """Return (data, ftype, note). Data always passes the Orb's format rules."""
    ftype = kind_of(path)
    if ftype == TYPE_IMAGE:
        if raw:
            data = open(path, "rb").read()
            check_jpeg(data)
            return data, ftype, "sent as-is"
        data = convert_image(path, quality=quality, fit=fit)
        check_jpeg(data)
        return data, ftype, f"JPEG q{quality}"
    if raw:
        info = check_video_file(path)
        return open(path, "rb").read(), ftype, f"sent as-is, {info['duration']:.1f} s"
    data = convert_video(path, trim=trim, fit=fit)
    return data, ftype, "re-encoded H.264"


# ================================================================ operations

def upload_bytes(data: bytes, name: str, ftype: int, host=HOST, port=PORT,
                 verbose=False, linger=2.0, progress=True, timeout=90.0):
    with OrbConnection(host, port, timeout=timeout, verbose=verbose) as c:
        extra = c.request(CMD_FILE_START, file_start_payload(name, data, ftype))
        status, chunk = struct.unpack_from("<II", extra) if len(extra) >= 8 else (1, DEFAULT_CHUNK)
        if status != 1:
            raise ProtocolError(f"device refused the file (status={status})")
        chunk = chunk or DEFAULT_CHUNK
        total = math.ceil(len(data) / chunk)
        for idx in range(total):
            t0 = time.time()
            try:
                c.request(CMD_FILE_DATA, file_data_payload(idx, data[idx * chunk:(idx + 1) * chunk]))
            except socket.timeout:
                raise ProtocolError(f"no ack for chunk {idx + 1}/{total} "
                                    f"({idx * chunk} bytes sent) within {timeout:.0f} s")
            dt = time.time() - t0
            if dt > 2 and (verbose or progress):
                print(f"\n  slow ack: chunk {idx + 1} took {dt:.1f} s")
            if progress and not verbose and total > 1:
                print(f"\r  {idx + 1}/{total} chunks", end="", flush=True)
        if progress and not verbose and total > 1:
            print()
        if linger > 0:
            c.linger(linger)


def delete(name: str, host=HOST, port=PORT, verbose=False) -> bytes:
    with OrbConnection(host, port, verbose=verbose) as c:
        return c.request(CMD_DELETE, delete_payload(name))


def send_text(text: str, host=HOST, port=PORT, verbose=False) -> bytes:
    with OrbConnection(host, port, verbose=verbose) as c:
        return c.request(CMD_TEXT, text_payload(text))


# ================================================================ self-test

def selftest():
    # frames copied from the captures
    assert build_frame(CMD_TEXT, 1, text_payload("battery show"))[:16].hex() == \
        "5043434300010a001e0100000100b7e8"
    assert build_frame(CMD_DELETE, 1, delete_payload("all")).hex() == \
        "504343430001090" "01b00000001004ed2" "0300616c6c000000000000"
    p = file_start_payload("video_20261218111624489.mp4", b"\0" * 0x1fb764, TYPE_VIDEO)
    assert p[2 + 27:2 + 27 + 10].hex() == "64b71f00" "00000000" "0400"
    p = file_start_payload("image_20261217165409727.jpg", b"\0" * 7024, TYPE_IMAGE)
    assert p[2 + 27:2 + 27 + 10].hex() == "701b0000" "00000000" "0100"

    # format checks
    from PIL import Image
    good = convert_image_from(Image.new("RGB", (1, 1), (0, 200, 0)))
    check_jpeg(good)
    buf = io.BytesIO(); Image.new("RGB", (640, 480)).save(buf, "JPEG")
    try:
        check_jpeg(buf.getvalue()); raise AssertionError("640x480 accepted")
    except MediaError:
        pass
    buf = io.BytesIO(); Image.new("RGB", (SIZE, SIZE)).save(buf, "JPEG", progressive=True)
    try:
        check_jpeg(buf.getvalue()); raise AssertionError("progressive accepted")
    except MediaError:
        pass

    # round trip against a fake device
    import threading
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    got = {}

    def device():
        conn, _ = srv.accept()
        f = OrbConnection.__new__(OrbConnection)
        f.sock, f.verbose = conn, False
        buf = b""
        _, seq, pl = f.recv()
        nl = struct.unpack_from("<H", pl)[0]
        size, _, ftype, crc = struct.unpack_from("<IIHI", pl, 2 + nl)
        conn.sendall(build_frame(7, seq, struct.pack("<HHII", 3, 8, 1, 0x1800)))
        while len(buf) < size:
            _, seq, pl = f.recv()
            ln = struct.unpack_from("<I", pl, 8)[0]
            buf += pl[12:12 + ln]
            conn.sendall(build_frame(7, seq, struct.pack("<HH", 5, 0)))
        got["ok"] = zlib.crc32(buf) == crc and ftype == TYPE_VIDEO
        conn.close()

    t = threading.Thread(target=device)
    t.start()
    upload_bytes(bytes(range(256)) * 60, "video_x.mp4", TYPE_VIDEO,
                 "127.0.0.1", srv.getsockname()[1], linger=0.2, progress=False)
    t.join()
    assert got.get("ok"), "fake device saw a bad file"
    print("selftest OK")


def convert_image_from(img) -> bytes:
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
        img.save(f, "PNG")
    try:
        return convert_image(f.name)
    finally:
        os.unlink(f.name)


# ================================================================ CLI

def main():
    ap = argparse.ArgumentParser(description="UM-ER-04 Orb tool")
    ap.add_argument("--host", default=HOST)
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="action", required=True)

    up = sub.add_parser("upload", help="upload images and/or videos")
    up.add_argument("files", nargs="+")
    up.add_argument("--raw", action="store_true",
                    help="send files unchanged; refused if they break the format rules")
    up.add_argument("--trim", action="store_true",
                    help=f"cut videos longer than {MAX_VIDEO_SEC} s instead of refusing")
    up.add_argument("--fit", choices=["cover", "contain"], default="cover",
                    help="cover = centre-crop to 480x480 (default), contain = black bars")
    up.add_argument("--quality", type=int, default=90, help="JPEG quality")
    up.add_argument("--linger", type=float, default=2.0,
                    help="seconds to keep the connection open after the last chunk")
    up.add_argument("--timeout", type=float, default=90.0,
                    help="seconds to wait for each ack; the Orb can pause ~40 s while writing (default 90)")
    up.add_argument("--dump", metavar="DIR", help="also save the exact bytes sent into DIR")

    ck = sub.add_parser("check", help="validate/convert files without uploading")
    ck.add_argument("files", nargs="+")
    ck.add_argument("--raw", action="store_true", help="check the files exactly as they are")
    ck.add_argument("--trim", action="store_true")
    ck.add_argument("--fit", choices=["cover", "contain"], default="cover")
    ck.add_argument("--quality", type=int, default=90)
    ck.add_argument("--out", metavar="DIR",
                    help="save the converted files into DIR (e.g. for USB mode)")

    sub.add_parser("delete-all", help="delete every file on the Orb")
    de = sub.add_parser("delete", help="delete one file by its Orb name")
    de.add_argument("name")

    cm = sub.add_parser("cmd", help='send a raw text command, e.g. "battery show"')
    cm.add_argument("text")

    for what in ("volume", "brightness"):
        p = sub.add_parser(what, help=f"{what} up/down by N steps (new videos may "
                           "seem silent if the volume is at 0)" if what == "volume"
                           else f"{what} up/down by N steps")
        p.add_argument("direction", choices=["up", "down"])
        p.add_argument("steps", type=int, nargs="?", default=1)

    sub.add_parser("selftest", help="offline protocol check")
    a = ap.parse_args()

    if a.action == "selftest":
        selftest()
        return

    if a.action == "cmd":
        extra = send_text(a.text, a.host, a.port, a.verbose)
        val = struct.unpack("<I", extra)[0] if len(extra) == 4 else None
        print(f"reply: {extra.hex()}" + (f"  (u32 {val} / {val:#010x})" if val is not None else ""))
        return

    if a.action in ("volume", "brightness"):
        text = f"{a.action} {'+' if a.direction == 'up' else '-'}"
        for i in range(max(1, a.steps)):
            send_text(text, a.host, a.port, a.verbose)
            time.sleep(0.3)
        print(f"sent {text!r} x{max(1, a.steps)}")
        return

    if a.action in ("delete", "delete-all"):
        name = "all" if a.action == "delete-all" else a.name
        extra = delete(name, a.host, a.port, a.verbose)
        print(f"deleted {name!r}  (reply {extra.hex()})")
        return

    failed = 0
    for path in a.files:
        try:
            data, ftype, note = prepare(path, raw=a.raw, trim=a.trim,
                                        fit=getattr(a, "fit", "cover"),
                                        quality=getattr(a, "quality", 90))
        except (MediaError, OSError) as e:
            print(f"REFUSED {path}: {e}", file=sys.stderr)
            failed += 1
            continue
        kind = "image" if ftype == TYPE_IMAGE else "video"
        if a.action == "check":
            print(f"OK {path}: {kind}, {len(data)} bytes ({note})")
            if a.out:
                os.makedirs(a.out, exist_ok=True)
                ext = ".jpg" if ftype == TYPE_IMAGE else ".mp4"
                dest = os.path.join(a.out, os.path.splitext(os.path.basename(path))[0] + ext)
                with open(dest, "wb") as f:
                    f.write(data)
                print(f"  saved {dest}")
            continue
        name = make_name(ftype)
        if a.dump:
            os.makedirs(a.dump, exist_ok=True)
            open(os.path.join(a.dump, name), "wb").write(data)
        print(f"{path}: {kind}, {len(data)} bytes ({note}) -> {name}")
        try:
            upload_bytes(data, name, ftype, a.host, a.port, a.verbose, a.linger,
                         timeout=a.timeout)
        except (OSError, ProtocolError) as e:
            print(f"FAILED {path}: {e}", file=sys.stderr)
            failed += 1
            continue
        print("  uploaded")
        time.sleep(0.5)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
