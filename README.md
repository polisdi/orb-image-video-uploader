# ORB Images/Video uploader

Upload photos and videos to a **UM-ER-04 "Orb"** Wi-Fi display (the 480×480 "crystal ball" photo/video player) from a computer, without the Android app.

The Orb's network protocol was reverse-engineered from packet captures of the official app. This tool converts your files to a format the Orb accepts, uploads them, and can also delete files and change volume and brightness. See [PROTOCOL.md](PROTOCOL.md) for the protocol details.

> Unofficial project. It's not affiliated with the maker of the device or its app. Use at your own risk.

## Features

- Upload images and videos. Any common format is converted automatically:
  - images → 480×480 baseline JPEG
  - videos → 480×480 MP4 with H.264 video, 24 fps, and MP3 audio when the source has sound
- Centre-crop to a square by default, or letterbox with `--fit contain`.
- Refuse files the Orb can't take, such as videos over 200 s. `--trim` cuts long videos instead.
- Delete all files, or delete one file by name.
- Volume, brightness, and raw text commands.
- An offline self-test that checks the protocol encoder against frames from the captures.

## Requirements

- Python 3.8+
- [Pillow](https://pypi.org/project/Pillow/) for images: `pip install -r requirements.txt`
- `ffmpeg` and `ffprobe` on your `PATH` for videos, built with `libx264` and `libmp3lame`. Most distro builds include both.
- A computer connected to the Orb's own Wi-Fi network. The Orb is at `192.168.169.1`, port `10023`.

## Connecting to the Orb

The Orb runs its own Wi-Fi network. Your computer has to join that network, not your home Wi-Fi.

1. **Charge the Orb** if it doesn't respond out of the box.
2. **Turn it on.** Hold the power button for about 3 seconds, until the display wakes up.
3. **Join its Wi-Fi network from your computer.**
   - **Network name:** usually `MEB_XXXX` or `MEB-XXXX`, where `XXXX` is unique to each unit (for example `MEB_ED9E`). Some units use an `MB…` name instead.
   - **Password:** factory default `12345678`.
   - **The network may only appear for about 1 minute after the Orb starts.** If it disappears, restart the Orb and connect again.
4. **Check the connection.** Your computer should get an address like `192.168.169.2`, and the Orb should answer at `192.168.169.1`:
   ```bash
   ping 192.168.169.1
   ```
   On Linux you can also connect from the terminal:
   ```bash
   nmcli dev wifi connect MEB_XXXX password 12345678
   ```

While the computer is on the Orb's network, it has no internet access through that Wi-Fi. If you need both at once, use a second Wi-Fi adapter, such as a USB dongle.

If something doesn't work, check things in this order: power → Wi-Fi connection → file format (this tool handles that) → volume and brightness.

### USB mode, [Windows only] (alternative, no Wi-Fi)

The Orb can also be loaded over USB, like a memory stick:

1. Turn the Orb off and plug it into a computer.
2. Hold the back button for **only 2–3 seconds**, until a USB logo shows on the globe.
3. A drive opens on the computer. Copy your 480×480 MP4 files into it.

If the Orb starts playing its preloaded videos instead, you held the button too long. Turn it off, unplug it, and try again.

To convert files for USB mode, run `python3 orb_upload.py check --out usb_ready/ clip1.mov clip2.mp4`. The converted files land in `usb_ready/`. Some guides say USB mode is video-only. Over Wi-Fi, JPEG photos work too.

## Quick start

```bash
pip install -r requirements.txt
python3 orb_upload.py selftest            # offline check, no device needed

# connect to the Orb's Wi-Fi, then:
python3 orb_upload.py upload photo.jpg holiday.mov
```

## Usage

```bash
# Upload (images and videos can be mixed)
python3 orb_upload.py upload photo.png clip.mp4
python3 orb_upload.py upload wide.jpg --fit contain   # black bars instead of cropping
python3 orb_upload.py upload long.mp4 --trim          # cut videos to 200 s
python3 orb_upload.py upload ready.mp4 --raw          # send unchanged, only if it already meets the rules
python3 orb_upload.py upload photo.jpg --dump out/    # also keep a copy of exactly what was sent

# Check files without uploading
python3 orb_upload.py check photo.png clip.mp4
python3 orb_upload.py check --raw ready.mp4
python3 orb_upload.py check --out usb_ready/ clip.mov  # convert and save, e.g. for USB mode

# Delete
python3 orb_upload.py delete-all
python3 orb_upload.py delete video_20261218144347826.mp4

# Settings
python3 orb_upload.py volume up 3
python3 orb_upload.py volume down 1
python3 orb_upload.py brightness up 2
python3 orb_upload.py cmd "battery show"              # any raw text command

# Global options
python3 orb_upload.py -v ...                          # print every protocol frame
python3 orb_upload.py --host 192.168.169.1 --port 10023 ...
```

### Upload options

| Option | Default | Meaning |
|---|---|---|
| `--fit cover\|contain` | `cover` | `cover` crops to fill 480×480; `contain` pads with black |
| `--quality N` | `90` | JPEG quality for converted images |
| `--trim` | off | Cut videos longer than 200 s, instead of refusing them |
| `--raw` | off | Send files unchanged; refused if they break the format rules |
| `--timeout S` | `90` | Seconds to wait for each chunk ack; the Orb can pause ~40 s while writing |
| `--linger S` | `2` | Seconds to keep the connection open after the last chunk |
| `--dump DIR` | — | Save a copy of the exact bytes sent |

## Format rules

Files are converted to meet these rules. With `--raw`, files that don't meet them are refused.

| Type | Rule |
|---|---|
| Image | Baseline (non-progressive) JPEG, exactly 480×480 |
| Video | MP4 container, one H.264 video stream at exactly 480×480, MP3 audio or none, at most 200 s |

Video conversion follows the official app: H.264 Main profile, level 3.0, CRF 26, 24 fps, keyframe every 2 s, cut to whole seconds. The tool adds MP3 128 kbit/s, 44.1 kHz stereo audio when the source has sound.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Video plays but there's no sound, or only faint noise and clicks | The Orb's volume is at or near zero. Run `python3 orb_upload.py volume up 5`. |
| Red triangle with an exclamation mark after an upload | The upload was cut off, or a broken file is on the Orb. Run `delete-all`, then upload again. |
| `no ack for chunk N` or `timed out` | Weak Wi-Fi, or the Orb is busy. Move closer and retry. Large uploads can pause for tens of seconds. |
| `ConnectionError: device closed the connection` on `cmd` | The Orb doesn't know that text command. Unknown commands close the connection instead of replying. |
| Can't connect at all | Make sure the computer is on the Orb's Wi-Fi and `ping 192.168.169.1` answers. Power-cycling the Orb helps after errors. |

## Tools

These are in `tools/` and are only needed for further reverse-engineering:

- `extract_from_pcap.py capture.pcapng out_dir`: lists every Orb protocol frame in a pcapng capture and saves the uploaded files. It uses only the Python standard library.
- `test_audio.py [A B C D E]`: makes and uploads 10 s test clips with different audio encodings. Each clip has a coloured card and a beeping tone, so you can tell which formats play.

## Status

What has been tested against a real Orb:

| Feature | Status |
|---|---|
| Image upload | Tested |
| Video upload, with and without audio (AAC and MP3, mono and stereo) | Tested |
| Delete all | Tested |
| Delete one file by name | Implemented from captures; not yet tested on the device |
| Volume, brightness, mode, loop, battery commands | Tested (the meaning of the `battery show` reply is unknown) |
| Listing files on the Orb | Unknown; not seen in any capture |

## License

MIT, see [LICENSE](LICENSE).
