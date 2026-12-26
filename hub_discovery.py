"""Finds Harmony-NG Hubs on the local network, the way the Harmony-NG app does (mDNS / DNS-SD).

A Harmony-NG Hub advertises _harmony-ng._tcp.local: an SRV record (its host, port 8089), an
A record (its IPv4 address) and a TXT record whose `id` is the Hub's unit id, plus `name`,
`ver`, `api` and `auth` (Harmony-NG docs/API.md, 1.11). This sends one-shot queries from an
ordinary port, which mDNS responders answer straight back to that port (RFC 6762, 6.7), so
it needs no listener on port 5353 (Windows holds that). Standard library only; nothing is
sent anywhere but the local network's mDNS address.
"""

import socket
import struct
import time

SERVICE = "_harmony-ng._tcp.local"
MDNS = ("224.0.0.251", 5353)
PTR, A, TXT, SRV = 12, 1, 16, 33


def query(name=SERVICE, qtype=PTR):
    """An mDNS question, asking for a unicast answer (the QU bit)."""
    q = b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\x00"
    return struct.pack(">HHHHHH", 0, 0, 1, 0, 0, 0) + q + struct.pack(">HH", qtype, 0x8001)


def _name(msg, i):
    """A DNS name at offset i (with compression); returns (name, offset after it)."""
    parts, end, hops = [], None, 0
    while True:
        n = msg[i]
        if n == 0:
            i += 1
            break
        if n & 0xC0 == 0xC0:
            if end is None:
                end = i + 2
            i = struct.unpack(">H", msg[i:i + 2])[0] & 0x3FFF
            hops += 1
            if hops > 20:
                raise ValueError("name loop")
            continue
        parts.append(msg[i + 1:i + 1 + n].decode("utf-8", "replace"))
        i += 1 + n
    return ".".join(parts), (end if end is not None else i)


def parse(msg):
    """The records in one mDNS message: [(name, type, data)]."""
    _, _, qd, an, ns, ar = struct.unpack(">HHHHHH", msg[:12])
    i = 12
    for _ in range(qd):
        _, i = _name(msg, i)
        i += 4
    out = []
    for _ in range(an + ns + ar):
        name, i = _name(msg, i)
        rtype, _, _, rdlen = struct.unpack(">HHIH", msg[i:i + 10])
        i += 10
        rd = msg[i:i + rdlen]
        if rtype == PTR:
            data = _name(msg, i)[0]
        elif rtype == SRV:
            _, _, port = struct.unpack(">HHH", rd[:6])
            data = (_name(msg, i + 6)[0], port)
        elif rtype == A and rdlen == 4:
            data = socket.inet_ntoa(rd)
        elif rtype == TXT:
            data, j = {}, 0
            while j < len(rd):
                n = rd[j]
                kv = rd[j + 1:j + 1 + n].decode("utf-8", "replace")
                k, _, v = kv.partition("=")
                if k:
                    data[k.lower()] = v
                j += 1 + n
        else:
            data = None
        out.append((name.lower().rstrip("."), rtype, data))
        i += rdlen
    return out


def hubs_from(records):
    """Hubs described by a set of records: [{id, name, address, port, url, version, auth}]."""
    ptrs = [d for n, t, d in records if t == PTR and n == SERVICE.lower() and d]
    srv = {n: d for n, t, d in records if t == SRV and d}
    txt = {n: d for n, t, d in records if t == TXT and d is not None}
    addr = {n: d for n, t, d in records if t == A and d}
    found = {}
    for inst in ptrs:
        key = inst.lower().rstrip(".")
        host, port = srv.get(key, (None, 8089))
        ip = addr.get((host or "").lower().rstrip("."))
        t = txt.get(key, {})
        if not ip:
            continue
        hub_id = t.get("id") or key
        found[hub_id] = {
            "id": t.get("id"), "name": t.get("name") or inst.split("._harmony-ng")[0],
            "address": ip, "port": port, "url": f"http://{ip}:{port}",
            "version": t.get("ver"), "auth": t.get("auth") in ("1", "true", "yes"),
        }
    return sorted(found.values(), key=lambda h: (h["name"].lower(), h["id"] or ""))


def local_ipv4s():
    ips = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    return [ip for ip in ips if not ip.startswith("127.")] or ["0.0.0.0"]


def discover(timeout=2.0):
    """Asks on every local network, waits up to `timeout` seconds, returns the Hubs found."""
    records = []
    socks = []
    for ip in local_ipv4s():
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
            if ip != "0.0.0.0":
                s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(ip))
            s.bind((ip, 0))
            s.setblocking(False)
            s.sendto(query(), MDNS)
            socks.append(s)
        except OSError:
            continue
    end = time.monotonic() + timeout
    sent_again = False
    while time.monotonic() < end and socks:
        if not sent_again and time.monotonic() > end - timeout / 2:
            for s in socks:                        # once more, in case the first was lost
                try:
                    s.sendto(query(), MDNS)
                except OSError:
                    pass
            sent_again = True
        import select
        ready, _, _ = select.select(socks, [], [], 0.1)
        for s in ready:
            try:
                msg, _ = s.recvfrom(9000)
                records += parse(msg)
            except (OSError, ValueError, struct.error, IndexError):
                continue
    for s in socks:
        s.close()
    return hubs_from(records)


if __name__ == "__main__":
    for h in discover():
        print(h)
