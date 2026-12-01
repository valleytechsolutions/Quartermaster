import glob
import importlib.util
import os
import socket
import sys
import time

spec = importlib.util.spec_from_file_location("radiod", "/usr/lib/quartermaster/radiod.py")
radiod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(radiod)


def mac(raw):
    return ":".join("%02X" % b for b in raw)


vifs = sorted(os.path.basename(p) for p in glob.glob("/sys/class/net/qmmon*"))
if not vifs:
    sys.exit("No Quartermaster monitor is running. Start Biscuit Node first, then run this again.")
vif = vifs[0]
own = bytes.fromhex(open("/sys/class/net/%s/address" % vif).read().strip().replace(":", ""))
phy = os.path.basename(os.path.realpath("/sys/class/net/%s/phy80211" % vif))
driver = os.path.basename(os.path.realpath("/sys/class/net/%s/device/driver" % vif))
shared = sorted(p.split("/")[4] for p in glob.glob("/sys/class/net/*/phy80211")
                if os.path.basename(os.path.realpath(p)) == phy)
print("Listening on %s for 60 seconds. Please wait..." % vif)
sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3))
sock.bind((vif, 0))
sock.settimeout(0.5)
end = time.monotonic() + 60
kinds = {"beacon": 0, "probe": 0, "action": 0, "data": 0, "control": 0, "other": 0}
to_me = 0
espnow = {}
samples = {}
while time.monotonic() < end:
    try:
        raw = sock.recv(4096)
    except socket.timeout:
        continue
    head = radiod.radiotap_head(raw)
    if not head or head[3] is None:
        continue
    fr = raw[head[0]:head[1]]
    if len(fr) < 10:
        continue
    t = fr[0]
    if t == 0x80:
        kinds["beacon"] += 1
    elif t in (0x40, 0x50):
        kinds["probe"] += 1
    elif t & 0xFC == 0xD0 and t != 0xD4:
        kinds["action"] += 1
    elif t & 0x0C == 0x08:
        kinds["data"] += 1
    elif t & 0x0C == 0x04:
        kinds["control"] += 1
    else:
        kinds["other"] += 1
    if fr[4:10] == own:
        to_me += 1
    if len(fr) >= 39 and t & 0xFC == 0xD0 and fr[24:28] == b"\x7f\x18\xfe\x34":
        got = radiod.read_espnow(fr)
        msg = radiod.read_enow(got[2]) if got else None
        key = "%s->%s" % (mac(fr[10:16]), "ALL" if fr[4:10] == b"\xff" * 6 else mac(fr[4:10]))
        espnow.setdefault(key, set()).add(str(msg[0]) if msg else "?")
        samples.setdefault(mac(fr[10:16]), raw[:head[1]].hex())
print("Radio %s %s (%s), interfaces on it: %s" % (phy, driver, mac(own), " ".join(shared)))
print("Heard: " + ", ".join("%s %d" % kv for kv in kinds.items()) + ", addressed to us %d" % to_me)
print("ESP-NOW from other devices: " + (" | ".join("%s types %s" % (k, ",".join(sorted(v))) for k, v in
                                                  sorted(espnow.items())[:6]) or "none"))
for who, data in sorted(samples.items())[:3]:
    print("Sample from %s: %s" % (who, data[:160]))
