import glob
import importlib.util
import os
import platform
import re
import socket
import subprocess
import sys
import time

spec = importlib.util.spec_from_file_location("radiod", "/usr/lib/quartermaster/radiod.py")
radiod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(radiod)


def mac(raw):
    return ":".join("%02X" % b for b in raw)


def read(path):
    try:
        with open(path) as handle:
            return handle.read().strip()
    except OSError:
        return ""


vifs = sorted(os.path.basename(p) for p in glob.glob("/sys/class/net/qmmon*"))
if not vifs:
    sys.exit("No Quartermaster monitor is running. Start Biscuit node or JCMK node under Node first, then run this again.")
vif = vifs[0]
factory = bytes.fromhex(read("/sys/class/net/%s/address" % vif).replace(":", ""))
own = bytes(radiod.pager_address(factory)) if hasattr(radiod, "pager_address") else factory
phy = os.path.basename(os.path.realpath("/sys/class/net/%s/phy80211" % vif))
driver = os.path.basename(os.path.realpath("/sys/class/net/%s/device/driver" % vif))
shared = sorted(p.split("/")[4] for p in glob.glob("/sys/class/net/*/phy80211")
                if os.path.basename(os.path.realpath(p)) == phy)
info = subprocess.run(["iw", "dev", vif, "info"], capture_output=True, text=True).stdout
channel = re.search(r"channel .*", info)
flags = read("/sys/kernel/debug/ieee80211/%s/hwflags" % phy)
print("Listening on %s for 60 seconds. Please wait..." % vif)
sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3))
sock.bind((vif, 0))
sock.settimeout(0.5)
end = time.monotonic() + 60
kinds = {"beacon": 0, "mgmt": 0, "action": 0, "data": 0, "control": 0}
unicast = {"mgmt": 0, "action": 0, "data": 0}
to_us = retries = acks = 0
espnow = {}
texts = {}
mine = {}
while time.monotonic() < end:
    try:
        raw = sock.recv(4096)
    except socket.timeout:
        continue
    head = radiod.radiotap_head(raw)
    if head and head[3] is None:
        sent = radiod.read_espnow(raw[head[0]:head[1]])
        if sent and sent[1] == own:
            msg = radiod.read_enow(sent[2])
            if msg:
                mine[msg[0]] = mine.get(msg[0], 0) + 1
                texts.setdefault(("us", msg[0]), msg[2][:90])
        continue
    if not head:
        continue
    fr = raw[head[0]:head[1]]
    if len(fr) < 10:
        continue
    t = fr[0]
    kind = "beacon" if t == 0x80 else "control" if t & 0x0C == 0x04 else "data" if t & 0x0C == 0x08 else \
        "action" if t & 0xF0 == 0xD0 else "mgmt"
    kinds[kind] += 1
    if t == 0xD4 and fr[4:10] == own:
        acks += 1
    if kind in unicast and not fr[4] & 1 and fr[4:10] != own:
        unicast[kind] += 1
    if kind != "control" and fr[4:10] == own:
        to_us += 1
        retries += bool(fr[1] & 0x08)
    if len(fr) >= 39 and t & 0xFC == 0xD0 and fr[24:28] == b"\x7f\x18\xfe\x34":
        got = radiod.read_espnow(fr)
        msg = radiod.read_enow(got[2]) if got else None
        key = "%s->%s" % (mac(fr[10:16]), "ALL" if fr[4:10] == b"\xff" * 6 else mac(fr[4:10]))
        espnow.setdefault(key, set()).add(str(msg[0]) if msg else "?")
        if msg:
            texts.setdefault((mac(fr[10:16]), msg[0]), msg[2][:90])
print("Kernel %s, %s %s, channel: %s, interfaces: %s%s" % (
    platform.release(), phy, driver, channel.group(0) if channel else "NONE", " ".join(shared),
    ", NO_VIRTUAL_MONITOR" if "NO_VIRTUAL_MONITOR" in flags else ""))
print("Heard: " + ", ".join("%s %d" % kv for kv in kinds.items()) +
      "; unicast to others: " + ", ".join("%s %d" % kv for kv in unicast.items()))
print("To us (%s): %d frames, %d retries, %d ACKs" % (mac(own), to_us, retries, acks))
print("ESP-NOW from other devices: " + (" | ".join("%s types %s" % (k, ",".join(sorted(v))) for k, v in
                                                  sorted(espnow.items())[:6]) or "none"))
print("We sent: " + (", ".join("type %d x%d" % kv for kv in sorted(mine.items())) or "nothing"))
for (who, kind), text in sorted(texts.items(), key=str)[:5]:
    print("Text %s type %d: %r" % (who, kind, bytes(text).rstrip(b"\0")))
