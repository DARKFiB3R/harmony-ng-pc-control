"""LZO1X and the lzop container, in pure Python, for 950 PC Control.

The 950 compresses each screen with BusyBox `lzop -1` (about 20-40 ms of its
CPU, against 130-190 ms for gzip). Python's standard library has no LZO, so the
decoder lives here. The encoder exists only for the simulator and the tests: it
writes valid LZO1X (literal runs, M3 and M4 matches) that any LZO1X decoder,
including this one, can read.

Every decoded block is checked against the Adler-32 or CRC-32 that lzop stores,
when the stream carries one.
"""

import struct
import zlib

LZOP_MAGIC = b"\x89LZO\x00\r\n\x1a\n"
F_ADLER32_D, F_ADLER32_C = 0x1, 0x2
F_H_EXTRA_FIELD = 0x40
F_CRC32_D, F_CRC32_C = 0x100, 0x200
F_H_FILTER = 0x800
F_H_CRC32 = 0x1000
MAX_BLOCK = 64 * 1024 * 1024


class LzoError(ValueError):
    pass


def _copy_match(out, dist, length):
    start = len(out) - dist
    if start < 0:
        raise LzoError("match distance before start of output")
    if dist >= length:
        out += out[start:start + length]
    else:
        pattern = bytes(out[start:])
        reps, rest = divmod(length, dist)
        out += pattern * reps + pattern[:rest]


def decompress(src, expected_len=None):
    """Decompress one raw LZO1X block (the classic bitstream, as lzop writes)."""
    src = memoryview(src)
    n = len(src)
    out = bytearray()
    ip = 0

    def byte():
        nonlocal ip
        if ip >= n:
            raise LzoError("input overrun")
        b = src[ip]
        ip += 1
        return b

    def run_length(t, base):
        nonlocal ip
        while True:
            if ip >= n:
                raise LzoError("input overrun in length")
            if src[ip]:
                break
            t += 255
            ip += 1
        return t + base + byte()

    def literals(count):
        nonlocal ip
        if ip + count > n:
            raise LzoError("literal run past end of input")
        out.extend(src[ip:ip + count])
        ip += count

    state = "loop"
    t = 0
    if n and src[0] > 17:
        t = byte() - 17
        if t < 4:
            literals(t)
            state = "match_after_state"
        else:
            literals(t)
            state = "first_literal_run"

    while True:
        if state == "loop":
            t = byte()
            if t >= 16:
                state = "match"
                continue
            if t == 0:
                t = run_length(0, 15)
            literals(t + 3)
            state = "first_literal_run"
            continue

        if state == "first_literal_run":
            t = byte()
            if t >= 16:
                state = "match"
                continue
            dist = 1 + 0x0800 + (t >> 2) + (byte() << 2)
            _copy_match(out, dist, 3)
            state = "match_done"
            continue

        if state == "match_after_state":
            t = byte()
            if t >= 16:
                state = "match"
                continue
            dist = 1 + (t >> 2) + (byte() << 2)
            _copy_match(out, dist, 2)
            state = "match_done"
            continue

        if state == "match":
            if t >= 64:
                dist = 1 + ((t >> 2) & 7) + (byte() << 3)
                _copy_match(out, dist, (t >> 5) + 1)
            elif t >= 32:
                t &= 31
                if t == 0:
                    t = run_length(0, 31)
                lo, hi = byte(), byte()
                _copy_match(out, 1 + ((lo >> 2) | (hi << 6)), t + 2)
            else:  # 16..31: M4, or the end-of-stream marker
                high = (t & 8) << 11
                t &= 7
                if t == 0:
                    t = run_length(0, 7)
                lo, hi = byte(), byte()
                dist = high + ((lo >> 2) | (hi << 6))
                if dist == 0:
                    if ip != n:
                        raise LzoError("data after end-of-stream marker")
                    if expected_len is not None and len(out) != expected_len:
                        raise LzoError(f"decoded {len(out)} bytes, expected {expected_len}")
                    return bytes(out)
                _copy_match(out, dist + 0x4000, t + 2)
            state = "match_done"
            continue

        if state == "match_done":
            t = src[ip - 2] & 3
            if t == 0:
                state = "loop"
                continue
            literals(t)
            state = "match_after_state"
            continue


# ---------------------------------------------------------------- encoder (tests, simulator)

def _emit_length(dst, t, base_token, limit):
    """Token with a small length field, extended by zero bytes when larger."""
    if t <= limit:
        dst.append(base_token | t)
    else:
        dst.append(base_token)
        extra = t - limit
        while extra > 255:
            dst.append(0)
            extra -= 255
        dst.append(extra)


def _emit_literal_run(dst, lit, at_start):
    if not lit:
        return
    if at_start and len(lit) <= 238:
        dst.append(17 + len(lit))
    else:
        t = len(lit) - 3  # len >= 4 here
        if t <= 15:
            dst.append(t)
        else:
            dst.append(0)
            extra = t - 15
            while extra > 255:
                dst.append(0)
                extra -= 255
            dst.append(extra)
    dst += lit


def compress(data, max_dist=0xBFFF):
    """Greedy LZO1X compressor (valid output; tuned for clarity, not ratio)."""
    data = bytes(data)
    n = len(data)
    # First pass: (literal bytes, match distance, match length) tuples.
    seq = []
    table = {}
    i = lit_start = 0
    while i + 3 <= n:
        key = data[i:i + 3]
        cand = table.get(key)
        table[key] = i
        if cand is not None and 0 < i - cand <= max_dist:
            length = 3
            while i + length < n and data[cand + length] == data[i + length] and length < 4096:
                length += 1
            seq.append((data[lit_start:i], i - cand, length))
            for j in range(i + 1, min(i + length, n - 2)):
                table[data[j:j + 3]] = j
            i += length
            lit_start = i
        else:
            i += 1
    tail = data[lit_start:]

    # The first run uses the 17+n start form; later runs of 1..3 bytes ride in
    # the previous match's two state bits. A match never comes first, because
    # the table is empty at position 0.
    out = bytearray()
    first = True
    for k, (lit, dist, length) in enumerate(seq):
        if first:
            _emit_literal_run(out, lit, True)
            first = False
        elif len(lit) >= 4:
            _emit_literal_run(out, lit, False)
        elif lit:
            out += lit  # already announced by the previous match's state bits
        nxt = seq[k + 1][0] if k + 1 < len(seq) else tail
        state = len(nxt) if len(nxt) <= 3 else 0
        t = length - 2
        if dist <= 0x800 and length <= 8:  # M2: two bytes
            d = dist - 1
            out.append(((length - 1) << 5) | ((d & 7) << 2) | state)
            out.append(d >> 3)
            continue
        if dist <= 0x4000:
            _emit_length(out, t, 32, 31)
            d = dist - 1
        else:
            d = dist - 0x4000
            _emit_length(out, t, 16 | ((d >> 11) & 8), 7)
            d &= 0x3FFF
        out += struct.pack("<H", (d << 2) | state)
    if first:
        _emit_literal_run(out, tail, True)
    elif len(tail) >= 4:
        _emit_literal_run(out, tail, False)
    elif tail:
        out += tail
    out += b"\x11\x00\x00"
    return bytes(out)


# ---------------------------------------------------------------- lzop container

class _Reader:
    def __init__(self, read):
        self._read = read

    def exact(self, count):
        buf = bytearray()
        while len(buf) < count:
            chunk = self._read(count - len(buf))
            if not chunk:
                raise LzoError("lzop stream ended early")
            buf += chunk
        return bytes(buf)

    def u8(self):
        return self.exact(1)[0]

    def u16(self):
        return struct.unpack(">H", self.exact(2))[0]

    def u32(self):
        return struct.unpack(">I", self.exact(4))[0]


def read_lzop(read):
    """Read one lzop stream from a read(n) callable; return the decoded bytes.

    Reads exactly the stream's bytes, so text that follows it on the same pipe
    is left in place.
    """
    r = _Reader(read)
    if r.exact(9) != LZOP_MAGIC:
        raise LzoError("not an lzop stream")
    version = r.u16()
    r.u16()  # library version
    if version >= 0x0940:
        r.u16()  # version needed to extract
    method = r.u8()
    if method not in (1, 2, 3):
        raise LzoError(f"unsupported lzop method {method}")
    if version >= 0x0940:
        r.u8()  # level
    flags = r.u32()
    if flags & F_H_FILTER:
        raise LzoError("lzop filters are not supported")
    r.u32()  # mode
    r.u32()  # mtime low
    if version >= 0x0940:
        r.u32()  # mtime high
    r.exact(r.u8())  # name
    r.u32()  # header checksum
    if flags & F_H_EXTRA_FIELD:
        r.exact(r.u32())
        r.u32()
    out = bytearray()
    while True:
        dst_len = r.u32()
        if dst_len == 0:
            return bytes(out)
        if dst_len > MAX_BLOCK:
            raise LzoError("lzop block too large")
        src_len = r.u32()
        d_adler = r.u32() if flags & F_ADLER32_D else None
        d_crc = r.u32() if flags & F_CRC32_D else None
        if src_len < dst_len:
            if flags & F_ADLER32_C:
                r.u32()
            if flags & F_CRC32_C:
                r.u32()
        data = r.exact(src_len)
        block = data if src_len == dst_len else decompress(data, dst_len)
        if d_adler is not None and zlib.adler32(block) & 0xFFFFFFFF != d_adler:
            raise LzoError("lzop block Adler-32 mismatch")
        if d_crc is not None and zlib.crc32(block) & 0xFFFFFFFF != d_crc:
            raise LzoError("lzop block CRC-32 mismatch")
        out += block


def write_lzop(data, block_size=256 * 1024):
    """lzop stream like `lzop -1 -c` from stdin (Adler-32 on both sides)."""
    flags = F_ADLER32_D | F_ADLER32_C
    head = struct.pack(">HHHBBIIII", 0x1030, 0x2080, 0x0940, 1, 1, flags, 0o100644, 0, 0) + b"\x00"
    out = bytearray(LZOP_MAGIC + head + struct.pack(">I", zlib.adler32(head) & 0xFFFFFFFF))
    for pos in range(0, len(data), block_size):
        block = data[pos:pos + block_size]
        comp = compress(block)
        d_adler = zlib.adler32(block) & 0xFFFFFFFF
        if len(comp) < len(block):
            out += struct.pack(">IIII", len(block), len(comp), d_adler, zlib.adler32(comp) & 0xFFFFFFFF) + comp
        else:
            out += struct.pack(">III", len(block), len(block), d_adler) + block
    out += b"\x00\x00\x00\x00"
    return bytes(out)
