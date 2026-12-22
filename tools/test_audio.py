#!/usr/bin/env python3
"""Make 10 s test clips (coloured card + beeping 440 Hz tone) with different
audio encodings and upload them to the Orb, bypassing the format checks.
usage: python3 test_audio.py [A B C D ...]   (default: all)"""
import os, subprocess, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import orb_upload as orb
from PIL import Image, ImageDraw, ImageFont

VARIANTS = {
    #     colour            label               audio ffmpeg args
    "A": ((220, 30, 30),  "A  AAC 44k stereo",  ["-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2"]),
    "B": ((30, 180, 30),  "B  AAC 22k mono",    ["-c:a", "aac", "-b:a", "64k", "-ar", "22050", "-ac", "1"]),
    "C": ((30, 60, 220),  "C  MP3 22k mono",    ["-c:a", "libmp3lame", "-b:a", "64k", "-ar", "22050", "-ac", "1"]),
    "D": ((230, 200, 0),  "D  MP3 16k mono",    ["-c:a", "libmp3lame", "-b:a", "32k", "-ar", "16000", "-ac", "1"]),
    "E": ((200, 0, 200),  "E  MP3 44k stereo",  ["-c:a", "libmp3lame", "-b:a", "128k", "-ar", "44100", "-ac", "2"]),
}
OUT = "test_media/audio"

def card(path, colour, label):
    img = Image.new("RGB", (480, 480), colour)
    d = ImageDraw.Draw(img)
    try:
        f = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 44)
        big = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 200)
    except OSError:
        f = big = ImageFont.load_default()
    d.text((240, 200), label[0], fill="white", font=big, anchor="mm")
    d.text((240, 370), label[3:], fill="white", font=f, anchor="mm")
    img.save(path)

def make(key):
    colour, label, aargs = VARIANTS[key]
    os.makedirs(OUT, exist_ok=True)
    png = f"{OUT}/{key}.png"; mp4 = f"{OUT}/{key}.mp4"
    card(png, colour, label)
    cmd = ["ffmpeg", "-v", "error", "-y", "-loop", "1", "-framerate", "24", "-i", png,
           "-f", "lavfi", "-i", "sine=frequency=440:beep_factor=4:sample_rate=48000",
           "-t", "10", "-map", "0:v", "-map", "1:a",
           "-c:v", "libx264", "-preset", "slower", "-crf", "26", "-profile:v", "main",
           "-level", "3.0", "-pix_fmt", "yuv420p", "-g", "48", "-r", "24"] + aargs + [mp4]
    subprocess.run(cmd, check=True)
    return mp4, label

keys = sys.argv[1:] or list(VARIANTS)
for k in keys:
    mp4, label = make(k)
    data = open(mp4, "rb").read()
    name = orb.make_name(orb.TYPE_VIDEO)
    print(f"{label}: {len(data)} bytes -> {name}", flush=True)
    orb.upload_bytes(data, name, orb.TYPE_VIDEO, progress=False)
    print("  uploaded", flush=True)
    time.sleep(1)
