import glob
import importlib.util
import os
import socket
import sys
import time

spec = importlib.util.spec_from_file_location("radiod", "/usr/lib/quartermaster/radiod.py")
radiod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(radiod)

NAMES = {1: "CORE_REQUEST", 2: "CORE_REPLY", 3: "HEARTBEAT", 4: "TEXT", 5: "ROLE_ASSIGN", 6: "OTA", 7: "FW_VERSION",
         8: "STOP_SCAN", 9: "STOP_ACK", 10: "CONFIG_UPDATE", 11: "CONFIG_ACK", 12: "CONFIG_REQUEST", 15: "ROLE_ACK",
         16: "ENCRYPT_CONFIG", 17: "IDENTIFY", 19: "WARDRIVE_BATCH", 26: "RELEASE"}


def mac(raw):
    return ":".join("%02X" % b for b in raw)


vifs = sorted(os.path.basename(p) for p in glob.glob("/sys/class/net/qmmon*"))
if not vifs:
    sys.exit("No Quartermaster monitor is running. Start Biscuit Node first, then run this again.")
vif = vifs[0]
own = open("/sys/class/net/%s/address" % vif).read().strip().upper()
print("Listening on %s (adapter %s, node sends as %s) for 40 seconds..." % (
    vif, own, mac(radiod.pager_address(bytes.fromhex(own.replace(":", ""))))
    if hasattr(radiod, "pager_address") else own))
me = {own, mac(radiod.pager_address(bytes.fromhex(own.replace(":", "")))) if hasattr(radiod, "pager_address") else own}
sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3))
sock.bind((vif, 0))
sock.settimeout(0.5)
end = time.monotonic() + 40
counts = {"frames": 0, "espnow": 0, "radiotap_refused": 0, "acks": 0}
freqs = {}
others = 0
shown = 0
while time.monotonic() < end:
    try:
        raw = sock.recv(4096)
    except socket.timeout:
        continue
    counts["frames"] += 1
    head = radiod.radiotap_head(raw)
    mhz = head[3] if head else None
    freqs[mhz] = freqs.get(mhz, 0) + 1
    length = raw[2] | raw[3] << 8 if len(raw) > 4 else 0
    fr = raw[length:]
    if len(fr) >= 10 and fr[0] == 0xD4:
        counts["acks"] += 1
        continue
    if len(fr) < 39 or fr[0] & 0xFC != 0xD0 or fr[24:28] != b"\x7f\x18\xfe\x34":
        continue
    counts["espnow"] += 1
    if head is None:
        counts["radiotap_refused"] += 1
    got = radiod.read_espnow(raw[head[0]:head[1]]) if head else radiod.read_espnow(fr)
    if got is None:
        print("  ESP-NOW frame the node cannot read, radiotap %s" % raw[:length].hex())
        continue
    dst, src, payload = got
    msg = radiod.read_enow(payload)
    kind = NAMES.get(msg[0], str(msg[0])) if msg else "not ENOW"
    text = msg[2][:70].decode("ascii", "replace") if msg else ""
    mine = mac(src) in me
    if not mine:
        others += 1
    if (not mine or shown < 5) and shown < 60:
        shown += 1
        print("  %s -> %s  %-14s %s%s" % (src.hex(":").upper(), dst.hex(":").upper(), kind, text,
                                          "" if head else "  [REFUSED by radiotap check]"))
print("Channels heard (MHz: frames): " + ", ".join("%s: %d" % (k, v) for k, v in sorted(freqs.items(), key=lambda i: -i[1])[:6]))
print("ESP-NOW messages from other devices (the Biscuit): %d" % others)
print("Done: %(frames)d frames, %(espnow)d ESP-NOW, %(acks)d ACKs, %(radiotap_refused)d refused by the radiotap check"
      % counts)
