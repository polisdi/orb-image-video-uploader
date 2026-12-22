# UM-ER-04 Orb protocol

This was reverse-engineered from packet captures of the official Android app. Everything here comes from observed traffic and tests against a real device; nothing comes from vendor documentation.

## Transport

- The Orb runs its own Wi-Fi access point. The device is `192.168.169.1`, and clients get addresses like `192.168.169.2`.
- TCP port **10023**.
- The app opens **one TCP connection per operation** (one upload, one delete, one command), then closes it.
- The protocol is strictly request/response. Send one frame, then wait for the reply before sending the next.

## Frame format

All integers are little-endian.

| Offset | Size | Field | Notes |
|---|---|---|---|
| 0 | 4 | magic | `PCCC` (ASCII) |
| 4 | 2 | version | always bytes `00 01` |
| 6 | 2 | cmd | command number |
| 8 | 4 | length | total frame length, header included |
| 12 | 2 | seq | 1, 2, 3 … per TCP connection; replies echo it |
| 14 | 2 | crc | CRC-16/XMODEM (poly 0x1021, init 0) over the whole frame, with this field set to 0 |
| 16 | … | payload | |

## Commands

### 7: Response (device → client)

```
u16 acked_cmd | u16 extra_len | extra[extra_len]
```

### 3: File start

```
u16 name_len | name | u32 file_size | u32 0 | u16 file_type | u32 crc32(file)
```

- `file_type`: `1` = JPEG image, `4` = MP4 video.
- The app names files `image_YYYYMMDDHHMMSSmmm.jpg` or `video_YYYYMMDDHHMMSSmmm.mp4`. The last three digits are milliseconds.
- `crc32` is the standard zlib CRC-32 of the whole file.
- Reply extra: `u32 status` (`1` = accepted) and `u32 max_chunk` (observed: `0x1800` = 6144).

### 5: File data

```
u32 1 | u32 chunk_index | u32 chunk_len | data[chunk_len]
```

- `chunk_index` starts at 0. Chunks are at most `max_chunk` bytes.
- Each chunk gets an empty reply (`extra_len` = 0). Wait for it before sending the next chunk.
- The Orb sometimes takes **tens of seconds** (up to ~40 s observed) to acknowledge a chunk, probably while writing flash. Use a long timeout.
- After the last ack, **keep the connection open for a moment** before closing. The app waits about 0.5 s. Closing at once makes the Orb drop the file and show a red error triangle.

### 9: Delete

```
u16 name_len | name | 6 zero bytes
```

- `name` is a stored file name, e.g. `video_20261218111624489.mp4`, or `all` to delete everything.
- The reply extra is 8 bytes. Their meaning is unknown, and the values vary.

### 10: Text command

```
char text[256] (zero-padded) | u16 text_len | text[text_len]
```

The text appears twice: once padded to 256 bytes, then again after its length.

| Text | Effect |
|---|---|
| `brightness +` / `brightness -` | display brightness |
| `volume +` / `volume -` | speaker volume (found by probing; not seen in app captures) |
| `mode switch` | switch display mode |
| `loop mode` | toggle looping through stored files |
| `battery show` | battery status; the reply value's meaning is unclear |

- The reply extra is a `u32`, and its meaning is unclear.
- **An unknown command makes the Orb close the connection** instead of replying. That lets you test whether a command exists.

## Media the Orb plays

| Type | What works |
|---|---|
| Image | Baseline JPEG, 480×480. The app sends ~quality 90, with all quantisation tables in one DQT marker and all Huffman tables in one DHT marker. |
| Video | MP4 with H.264 at 480×480. The app re-encodes with x264 Main@3.0, CRF 26, 24 fps, keyint 48. Audio tested OK: AAC-LC and MP3, mono and stereo, 16–44.1 kHz. |

## Example: upload of a 7024-byte JPEG

```
C→O  cmd 3  seq 1  name=image_20261217165409727.jpg size=7024 type=1 crc32=173d4c96
O→C  cmd 7  seq 1  03 00 08 00 | 01 00 00 00 | 00 18 00 00      (ok, chunk 6144)
C→O  cmd 5  seq 2  chunk 0, 6144 bytes
O→C  cmd 7  seq 2  05 00 00 00
C→O  cmd 5  seq 3  chunk 1, 880 bytes
O→C  cmd 7  seq 3  05 00 00 00
     (keep the socket open ~0.5–2 s, then close)
```
