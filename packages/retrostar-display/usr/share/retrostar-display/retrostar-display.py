#!/usr/bin/env python3
"""retrostar-display - live traffic display for an exhibition: "DECnet live".

Serves a full-screen page (index.html, amber VT terminal style) on
http://127.0.0.1:8023/ and its data on /api, once a second:

  - bytes per second in and out of two interfaces (default eth0, the
    LAN with the old machines, and wlan0, the uplink), from
    /sys/class/net/IF/statistics
  - frames by protocol (DECnet, LAT, MOP, IP, other), read with a
    packet socket (needs CAP_NET_RAW or root) on the LAN interface or,
    on a RetroStar router, on the bridge it is a port of (br0): there
    the frames from the tunnel are seen too, also while nothing is
    plugged into the LAN
  - DECnet nodes heard (hellos), LAT services announced, and an event
    log: nodes coming and going, logical links opened and closed

Node names come from the RetroStar server's node list (fetched every
15 minutes, kept in the state directory for a start without internet)
and from a local file of NAME ADDRESS lines, which wins.

Python 3 standard library only (Raspberry Pi OS Bookworm as it comes).

Usage: retrostar-display.py [--lan eth0] [--wan wlan0] [--capture IF]
                            [--nodes FILE] [--names-url URL] [--port 8023]
                            [--bind 127.0.0.1] [--no-promisc]

Copyright (C) 2026  Torsten Bülck (tuti)
SPDX-License-Identifier: GPL-2.0-or-later
"""
import argparse
import json
import os
import socket
import struct
import threading
import time
import urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HISTORY = 180                   # seconds of graph history
AVERAGE = 10                    # seconds the protocol rates are averaged
EVENTS = 40                     # event log lines kept
ETH_P_ALL = 0x0003
SOL_PACKET = 263
PACKET_ADD_MEMBERSHIP = 1
PACKET_MR_PROMISC = 1

PROTOS = ("DECnet", "LAT", "MOP", "IP", "other")
ETHERTYPES = {0x6003: "DECnet", 0x6004: "LAT", 0x6001: "MOP", 0x6002: "MOP",
              0x0800: "IP", 0x86DD: "IP", 0x0806: "IP"}
HERE = os.path.dirname(os.path.abspath(__file__))
NAMES_URL = "https://retrostar.classic-computing.de/api/decnet/nodes"
NAMES_EVERY = 900               # seconds between fetches of the node list
NAMES_RETRY = 60                # after a failed fetch
RECHECK = 10                    # seconds between checks of the capture interface

lock = threading.Lock()
state = {}


def now():
    return time.time()


def addr_str(a):
    return "%d.%d" % (a >> 10, a & 1023)


def load_nodes(path):
    """NAME ADDRESS per line (more columns and ; comments ignored)"""
    names = {}
    try:
        with open(path) as f:
            for line in f:
                w = line.split(";")[0].split()
                a = parse_addr(w[1]) if len(w) >= 2 else None
                if a is not None:
                    names[a] = w[0].upper()
    except OSError:
        pass
    return names


def parse_addr(s):
    """23.208 -> 23 << 10 | 208, else None"""
    try:
        area, node = (int(x) for x in s.split("."))
    except (AttributeError, ValueError):
        return None
    if 1 <= area <= 63 and 1 <= node <= 1023:
        return (area << 10) | node
    return None


def names_from_json(data):
    """[{"address": "23.208", "name": "HOWIE"}, ...] -> {addr: name}"""
    names = {}
    for n in json.loads(data):
        a = parse_addr(n.get("address"))
        if a is not None and n.get("name"):
            names[a] = str(n["name"]).upper()[:6]
    return names


class Names(threading.Thread):
    """keeps the sniffer's names: the server's list, then the local file"""

    def __init__(self, sniffer, url, path):
        super().__init__(daemon=True)
        self.sniffer, self.url, self.path = sniffer, url, path
        state = os.environ.get("STATE_DIRECTORY", "").split(":")[0]
        self.cache = os.path.join(state, "names.json") if state else None
        self.server = {}
        if self.cache:
            try:
                with open(self.cache, "rb") as f:
                    self.server = names_from_json(f.read())
            except (OSError, ValueError, AttributeError):
                pass
        self.apply()

    def apply(self):
        names = dict(self.server)
        names.update(load_nodes(self.path))
        with lock:
            self.sniffer.names = names

    def fetch(self):
        req = urllib.request.Request(
            self.url, headers={"User-Agent": "retrostar-display"})
        with urllib.request.urlopen(req, timeout=20) as r:
            data = r.read()
        self.server = names_from_json(data)
        if self.cache:
            tmp = self.cache + ".new"
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, self.cache)

    def run(self):
        while True:
            wait = NAMES_EVERY
            if self.url:
                try:
                    self.fetch()
                except (OSError, ValueError, AttributeError):
                    wait = NAMES_RETRY
            self.apply()
            time.sleep(wait)


def dn_addr(mac):
    """DECnet address from an AA-00-04-00-lo-hi MAC, else None"""
    if mac[:4] == b"\xaa\x00\x04\x00":
        return mac[4] | (mac[5] << 8)
    return None


class Counters:
    """bytes per second of one interface, from its statistics"""

    def __init__(self, name):
        self.name = name
        self.last = None
        self.rx = deque([0] * HISTORY, HISTORY)
        self.tx = deque([0] * HISTORY, HISTORY)
        self.rx_total = self.tx_total = 0

    def read(self, what):
        try:
            with open("/sys/class/net/%s/statistics/%s" % (self.name, what)) as f:
                return int(f.read())
        except (OSError, ValueError):
            return None

    def up(self):
        try:
            with open("/sys/class/net/%s/operstate" % self.name) as f:
                return f.read().strip() in ("up", "unknown")
        except OSError:
            return False

    def sample(self):
        rx, tx = self.read("rx_bytes"), self.read("tx_bytes")
        if rx is None or tx is None:
            self.rx.append(0)
            self.tx.append(0)
            self.last = None
            return
        if self.last:
            self.rx.append(max(0, rx - self.last[0]))
            self.tx.append(max(0, tx - self.last[1]))
        self.last = (rx, tx)
        self.rx_total, self.tx_total = rx, tx


class Sniffer:
    """frames on the LAN: protocols, DECnet nodes, LAT, links"""

    def __init__(self, lan, capture, promisc):
        self.lan = lan
        self.capture = capture  # set by --capture; None: choose
        self.ifname = capture or lan    # where it listens now
        self.names = {}         # addr -> name, kept by Names
        self.promisc = promisc
        self.error = None
        self.cur = {p: [0, 0] for p in PROTOS}     # this second: frames, bytes
        self.hist = {p: deque([0] * HISTORY, HISTORY) for p in PROTOS}
        self.recent = {p: deque([(0, 0)] * AVERAGE, AVERAGE) for p in PROTOS}
        self.nodes = {}         # addr -> dict(kind, last, hello)
        self.lat = {}           # (node, service) -> dict(last, ident, timer)
        self.latnode = {}       # LAT node name -> last
        self.links = {}         # (src, srclink, dst) -> opened
        self.events = deque(maxlen=EVENTS)

    def name(self, a):
        return self.names.get(a) or addr_str(a)

    def label(self, a):
        """NAME (23.208), or just the address without a name"""
        n = self.names.get(a)
        return "%s (%s)" % (n, addr_str(a)) if n else addr_str(a)

    def event(self, text):
        self.events.append((now(), text))

    # -- per frame
    def frame(self, data, outgoing):
        if len(data) < 14:
            return
        et = struct.unpack("!H", data[12:14])[0]
        if et == 0x8100 and len(data) >= 18:            # VLAN tag
            et = struct.unpack("!H", data[16:18])[0]
            payload = data[18:]
        else:
            payload = data[14:]
        proto = ETHERTYPES.get(et, "other")
        c = self.cur[proto]
        c[0] += 1
        c[1] += len(data) + 4
        src = data[6:12]
        if et == 0x6003:
            self.decnet(src, payload)
        elif et == 0x6004:
            self.lat_msg(payload)

    def decnet(self, src, p):
        if len(p) < 3:
            return
        n = p[0] | (p[1] << 8)              # length word
        m = p[2:2 + n]
        if not m:
            return
        flags = m[0]
        if flags & 0x80:                    # padding
            m = m[flags & 0x7F:]
            if not m:
                return
            flags = m[0]
        a = dn_addr(src)
        if flags & 1:                       # control message
            kind = (flags >> 1) & 7
            if kind == 5 and a is not None:     # Ethernet router hello
                self.hello(a, "Router", m[13] if len(m) > 13 else 64,
                           struct.unpack("<H", m[15:17])[0] if len(m) >= 17 else 15)
            elif kind == 6 and a is not None:   # Ethernet endnode hello
                self.hello(a, "Endnode", 0,
                           struct.unpack("<H", m[28:30])[0] if len(m) >= 30 else 15)
            return
        if (flags & 7) == 6 and len(m) >= 21:   # long data header
            dst = dn_addr(m[3:9])
            sa = dn_addr(m[11:17])
            nsp = m[21:]
            if dst is not None and sa is not None and nsp:
                self.nsp(sa, dst, nsp)

    def hello(self, a, kind, prio, timer):
        t = now()
        n = self.nodes.get(a)
        if n is None:
            self.event("%s meldet sich" % self.label(a))
            n = self.nodes[a] = {}
        n.update(kind=kind, last=t, timer=max(5, min(timer or 15, 120)))

    def nsp(self, sa, dst, m):
        f = m[0]
        if len(m) < 5:
            return
        dlink, slink = struct.unpack("<HH", m[1:5])
        if f in (0x18, 0x68):               # connect initiate (or again)
            key = (sa, slink, dst)
            if key not in self.links:
                self.links[key] = now()
                self.event("%s -> %s verbunden"
                           % (self.name(sa), self.name(dst)))
        elif f in (0x38, 0x48):             # disconnect initiate / confirm
            for key in [k for k in self.links
                        if (k[0], k[2]) in ((sa, dst), (dst, sa))
                        and k[1] in (dlink, slink)]:
                del self.links[key]
                self.event("%s -> %s getrennt"
                           % (self.name(key[0]), self.name(key[2])))

    def lat_msg(self, m):
        # service announcement: header, group mask, node, greeting, services
        if len(m) < 13 or (m[0] & 0xFC) != 0x28:
            return
        timer = m[10] or 30
        p = 13 + m[12]

        def ascic(p):
            if p >= len(m):
                return "", len(m)
            n = m[p]
            return m[p + 1:p + 1 + n].decode("latin-1", "replace"), p + 1 + n

        node, p = ascic(p)
        _greeting, p = ascic(p)
        if not node or p >= len(m):
            return
        t = now()
        if node not in self.latnode:
            self.event("LAT: %s kündigt Dienste an" % node)
        self.latnode[node] = t
        count = m[p]
        p += 1
        for _ in range(count):
            if p >= len(m):
                break
            p += 1                          # rating
            name, p = ascic(p)
            ident, p = ascic(p)
            if name:
                self.lat[(node, name)] = dict(last=t, ident=ident.strip(),
                                              timer=timer)

    # -- once a second
    def tick(self):
        t = now()
        for p in PROTOS:
            self.recent[p].append(tuple(self.cur[p]))
            self.hist[p].append(self.cur[p][1])
            self.cur[p] = [0, 0]
        for a, n in list(self.nodes.items()):
            if t - n["last"] > 3 * n["timer"] + 5:
                self.event("%s ist verstummt" % self.label(a))
                del self.nodes[a]
        for k, v in list(self.lat.items()):
            if t - v["last"] > 3 * v["timer"] + 5:
                del self.lat[k]
        for k, v in list(self.latnode.items()):
            if t - v > 300:
                del self.latnode[k]
        for k, v in list(self.links.items()):
            if t - v > 3600:                # never saw it end
                del self.links[k]

    def choose(self):
        """the bridge the LAN interface is a port of, else the LAN
        interface: a bridge port without a link gets nothing from the
        bridge, so only the bridge sees the frames from the tunnel then
        (and it still sees all of the LAN's, once each)"""
        if self.capture:
            return self.capture
        try:
            return os.path.basename(os.readlink(
                "/sys/class/net/%s/master" % self.lan))
        except OSError:
            return self.lan

    def listen(self, ifname):
        s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW,
                          socket.htons(ETH_P_ALL))
        try:
            s.bind((ifname, 0))
            # promiscuous: else the card drops the DECnet hellos
            # (multicast); a bridge passes all frames up only so
            if self.promisc:
                idx = socket.if_nametoindex(ifname)
                mreq = struct.pack("iHH8s", idx, PACKET_MR_PROMISC, 0, b"")
                s.setsockopt(SOL_PACKET, PACKET_ADD_MEMBERSHIP, mreq)
            s.settimeout(1)
        except OSError:
            s.close()
            raise
        return s

    def run(self):
        # The bridge may come after the service, or go: look again
        # every RECHECK seconds and after an error.
        while True:
            ifname = self.choose()
            try:
                s = self.listen(ifname)
            except OSError as e:
                with lock:
                    self.ifname = ifname
                    self.error = "kein Mitschnitt auf %s: %s" % (
                        ifname, e.strerror)
                time.sleep(RECHECK)
                continue
            with lock:
                self.ifname = ifname
                self.error = None
            check = time.time() + RECHECK
            while True:
                try:
                    data, addr = s.recvfrom(2048)
                except socket.timeout:
                    data = None
                except OSError:
                    break           # interface gone: choose again
                if data is not None:
                    with lock:
                        self.frame(data, addr[2] == socket.PACKET_OUTGOING)
                if time.time() >= check:
                    if self.choose() != ifname:
                        break
                    check = time.time() + RECHECK
            s.close()
            time.sleep(1)


def snapshot(lan, wan, sn):
    t = now()
    nodes = sorted(({"name": sn.name(a), "addr": addr_str(a), "kind": n["kind"],
                     "age": round(t - n["last"])}
                    for a, n in sn.nodes.items()),
                   key=lambda n: (n["kind"] != "Router", n["name"]))
    lat = sorted(({"service": k[1], "node": k[0], "ident": v["ident"]}
                  for k, v in sn.lat.items()), key=lambda x: x["service"])
    return {
        "time": t,
        "ifaces": [
            {"name": c.name, "role": role, "up": c.up(),
             "rx": list(c.rx), "tx": list(c.tx)}
            for c, role in ((lan, "lan"), (wan, "wan"))],
        "protos": [{"name": p,
                    "fps": sum(r[0] for r in sn.recent[p]) / AVERAGE,
                    "bps": sum(r[1] for r in sn.recent[p]) / AVERAGE}
                   for p in PROTOS],
        "nodes": nodes,
        "lat": lat,
        "links": len(sn.links),
        "capture": sn.ifname,
        "events": [{"t": e[0], "text": e[1]} for e in sn.events],
        "error": sn.error,
    }


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        # Esc on the page: /quit; kiosk.sh asks /quit-pending once a
        # second and then ends the browser (a page may not close a
        # window it did not open itself)
        if self.path == "/quit":
            state["quit"] = True
            body, ctype = b"ok", "text/plain"
        elif self.path == "/quit-pending":
            body = b"yes" if state.pop("quit", False) else b"no"
            ctype = "text/plain"
        elif self.path.startswith("/api"):
            with lock:
                body = json.dumps(state.get("snap", {})).encode()
            ctype = "application/json"
        elif self.path in ("/", "/index.html"):
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                body = f.read()
            ctype = "text/html; charset=utf-8"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def main():
    ap = argparse.ArgumentParser(description="DECnet live traffic display")
    ap.add_argument("--lan", default="eth0")
    ap.add_argument("--wan", default="wlan0")
    ap.add_argument("--nodes", default="/etc/retrostar-display/nodes",
                    help="local node names, NAME ADDRESS per line")
    ap.add_argument("--names-url", default=NAMES_URL,
                    help="the RetroStar server's node list; empty: none")
    ap.add_argument("--port", type=int, default=8023)
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--capture", default=None, metavar="IF",
                    help="where frames are read; default: the bridge the "
                         "LAN interface is a port of, else that interface")
    # without it the card drops the DECnet multicasts (hellos) and all
    # unicast between other machines, a bridge everything it forwards
    ap.add_argument("--no-promisc", dest="promisc", action="store_false",
                    help="leave the capture interface out of promiscuous mode")
    a = ap.parse_args()

    lan, wan = Counters(a.lan), Counters(a.wan)
    sn = Sniffer(a.lan, a.capture, a.promisc)
    Names(sn, a.names_url, a.nodes).start()
    threading.Thread(target=sn.run, daemon=True).start()

    def ticker():
        nxt = time.time()
        while True:
            nxt += 1
            time.sleep(max(0, nxt - time.time()))
            with lock:
                lan.sample()
                wan.sample()
                sn.tick()
                state["snap"] = snapshot(lan, wan, sn)

    threading.Thread(target=ticker, daemon=True).start()
    ThreadingHTTPServer((a.bind, a.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
