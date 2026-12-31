"""Passive Listen receiver choices and conservative tuning capabilities."""
import re
from quartermaster.aircraft import hackrf
from quartermaster.sdr import listen
from quartermaster.system import sticks

NO_DEVICE = "Connect an RTL-SDR or HackRF receiver"
CHOOSE = "Choose a Listen receiver in More > Receiver"
MISSING = "The selected Listen receiver is not connected"
HF_UNSUPPORTED = "AM broadcast needs an HF-capable receiver or supported direct sampling"
AMBIGUOUS = "Use one RTL-SDR or unique, unambiguous serial numbers"


def key(device):
    return device["kind"]+":"+(device.get("serial") or "@"+device["port"])


def inventory(app, facts=None):
    found = []
    facts = sticks.found() if facts is None else facts
    for index, item in enumerate(getattr(app.hw, "sdr", None) or []):
        detail = facts.get(item["port"])
        v3 = detail is not None and (detail.maker, detail.product) in \
            (("RTLSDRBlog", "Blog V3"), ("RTLSDRBlog", "Blog V3 R820T2"))
        found.append(dict(kind="rtl", port=item["port"], serial=detail.serial if detail else "",
                          label=sticks.model(detail), index=index, v4=sticks.v4(detail), v4l=sticks.v4l(detail), v3=v3))
    for item in getattr(app.hw, "hackrfs", None) or []:
        try:
            serial = hackrf.serial_number(item.get("serial"))
        except ValueError:
            continue
        found.append(dict(kind="hackrf", port=item["port"], serial=serial,
                          label=item.get("label", "HackRF"), pro=bool(re.search(r"\bhackrf pro\b", item.get("label", ""), re.I))))
    return found


def select(found, selected=""):
    if selected:
        matches = [d for d in found if key(d) == selected]
    elif len(found) == 1:
        matches = found
    else:
        raise ValueError(CHOOSE if found else NO_DEVICE)
    if len(matches) != 1:
        raise ValueError(CHOOSE if matches else MISSING)
    device = matches[0]
    rtl = [d for d in found if d["kind"] == "rtl"]
    if device["kind"] == "rtl" and len(rtl) > 1:
        serial = device["serial"]
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", serial) or sum(d.get("serial") == serial for d in rtl) != 1 or \
                serial.isdecimal() and int(serial) < len(rtl):
            raise ValueError(AMBIGUOUS)
    return device


def limits(device, hf="auto"):
    if device is None:
        return listen.LOW_HZ, listen.HIGH_HZ
    if device["kind"] == "hackrf":
        return (100_000 if device.get("pro") else 1_000_000), 5_999_750_000
    # V4 and V4L both have an HF upconverter. Playback still requires the
    # model-specific driver confirmation in Listen Session (V4 is not V4L).
    low = 500_000 if device.get("v4") or device.get("v4l") or (device.get("v3") and hf == "direct") else listen.LOW_HZ
    return low, listen.HIGH_HZ


def validate(device, hz, hf="auto"):
    low, high = limits(device, hf)
    if type(hz) is not int or not low <= hz <= high:
        raise ValueError(HF_UNSUPPORTED if type(hz) is int and hz < listen.LOW_HZ else
                         "This receiver cannot tune the selected frequency")


def selector(device):
    serial = device.get("serial", "")
    if serial and re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", serial):
        return serial
    return device.get("index", 0)


def presets(country, device=None, hf="auto"):
    result = list(listen.bands(country))
    low, high = limits(device, hf)
    step = 10_000 if country in ("US", "CA", "MX") else 9_000
    start, end = (530_000, 1_700_000) if step == 10_000 else (531_000, 1_602_000)
    start += max(0, (low-start+step-1)//step)*step
    if start <= end and low < listen.LOW_HZ:
        result.insert(1, listen.Band("amradio", "AM broadcast", listen.AM, frozenset(), start, end, step,
                                     min(end, max(start, 1_000_000 if step == 10_000 else 999_000)), ()))
    return [band for band in result if low <= band.low <= band.high <= high]
