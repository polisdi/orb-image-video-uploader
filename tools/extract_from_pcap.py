#!/usr/bin/env python3
"""Dump every PCCC frame in a pcapng and save uploaded files (pure stdlib).
usage: python3 extract_from_pcap.py capture.pcapng out_dir"""
import os, struct, sys

def packets(path):
    d = open(path, "rb").read(); i = 0
    while i + 12 <= len(d):
        btype, blen = struct.unpack_from("<II", d, i)
        if blen < 12: break
        if btype == 6:  # Enhanced Packet Block
            ts_hi, ts_lo, caplen = struct.unpack_from("<III", d, i + 12)
            yield ((ts_hi << 32) | ts_lo) / 1e6, d[i + 28:i + 28 + caplen]
        i += blen

streams = {}
for ts, pkt in packets(sys.argv[1]):
    if len(pkt) < 34 or pkt[12:14] != b"\x08\x00": continue
    ip = pkt[14:]; ihl = (ip[0] & 15) * 4
    if ip[9] != 6: continue
    tlen = struct.unpack_from(">H", ip, 2)[0]
    tcp = ip[ihl:tlen]; sport, dport, seq = struct.unpack_from(">HHI", tcp)
    data = tcp[(tcp[12] >> 4) * 4:]
    if not data: continue
    if dport == 10023: key, d = sport, "c2s"
    elif sport == 10023: key, d = dport, "s2c"
    else: continue
    st = streams.setdefault(key, {"t": ts, "c2s": {}, "s2c": {}})
    st[d][seq] = data

os.makedirs(sys.argv[2], exist_ok=True)

def frames(b):
    i = 0
    while i + 16 <= len(b):
        if b[i:i + 4] != b"PCCC":
            print("    !! desync at", i, "of", len(b)); return
        cmd, ln, seq = struct.unpack_from("<HIH", b, i + 6)
        yield cmd, seq, b[i + 16:i + ln]
        i += ln

for port, st in sorted(streams.items(), key=lambda kv: kv[1]["t"]):
    print(f"== stream port {port} t={st['t']:.3f}")
    for d in ("c2s", "s2c"):
        s = b"".join(st[d][k] for k in sorted(st[d]))
        name = None; buf = b""; nchunks = 0
        for cmd, seq, p in frames(s):
            if cmd == 5:
                nchunks += 1
                clen = struct.unpack_from("<I", p, 8)[0]; buf += p[12:12 + clen]
                continue
            if cmd == 7 and p[:2] == b"\x05\x00":
                nchunks += 1
                continue
            if cmd == 3:
                nl = struct.unpack_from("<H", p)[0]; name = p[2:2 + nl].decode()
                print(f"  {d} cmd=3 seq={seq} name={name} tail={p[2+nl:].hex()}")
            elif cmd == 10:
                print(f"  {d} cmd=10 seq={seq} text={p[258:]!r}")
            else:
                print(f"  {d} cmd={cmd} seq={seq} payload={p[:64].hex()} ({len(p)} B)")
        if nchunks:
            print(f"  {d} {nchunks} data chunks/acks, {len(buf)} bytes")
        if name and buf:
            open(os.path.join(sys.argv[2], name), "wb").write(buf)
