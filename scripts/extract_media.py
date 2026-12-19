"""Pull finished files out of VideoEditor.zip, even while it is still uploading.
Only media, subtitles and make_ad scripts in the numbered folders. Never .env or other settings."""
import mmap
import re
import struct
import sys
import zlib
from pathlib import Path

WANT = re.compile(r"VideoEditor/(\d+)/([^/\\]+\.(?:mp4|mov|srt|py|txt|mp3|wav|png|jpg))$", re.I)
src, dst = Path(sys.argv[1]), Path(sys.argv[2])
with open(src, "rb") as f:
    d = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
    p = 0
    while (p := d.find(b"PK\x03\x04", p)) >= 0 and p + 30 < len(d):
        flags, method = struct.unpack("<HH", d[p + 6:p + 10])
        crc, csize, usize, n, x = struct.unpack("<IIIHH", d[p + 14:p + 30])
        start = p + 30 + n + x
        m = WANT.match(d[p + 30:p + 30 + n].decode("utf-8", "replace"))
        p += 4
        if not m:
            continue
        out = dst / m[1] / m[2]
        if out.exists():
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp, got, ok, size = out.with_name(out.name + ".part"), 0, False, 0
        with open(tmp, "wb") as o:
            if method == 8:
                z, i = zlib.decompressobj(-15), start
                while i < len(d) and not z.eof:
                    b = z.decompress(d[i:i + (1 << 20)])
                    got, size, i = zlib.crc32(b, got), size + len(b), i + (1 << 20)
                    o.write(b)
                end = min(i, len(d)) - len(z.unused_data)
                if flags & 8 and z.eof:
                    t = d[end:end + 16]
                    crc = struct.unpack("<I", t[4:8] if t[:4] == b"PK\x07\x08" else t[:4])[0] if len(t) >= 8 else -1
                ok = z.eof and got == crc
            elif method == 0 and not flags & 8 and start + csize <= len(d):
                b = d[start:start + csize]
                o.write(b)
                ok = zlib.crc32(b) == crc
        if ok:
            tmp.rename(out)
            print("extracted", out.relative_to(dst), out.stat().st_size)
        else:
            tmp.unlink()
            print("incomplete", m[0])
