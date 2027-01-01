"""Kernel-enabled USB frequencies reach completed shared requests on every host."""

from copy import deepcopy

import pytest

from quartermaster.system import hardware, wifi_regulatory
from tests import test_shared_scan as helpers


make = helpers.make

PHY_TEXT = """Wiphy phy1
Supported interface modes:
 * managed
 * monitor
Band 1:
 * 2412 MHz [1] (20.0 dBm)
 * 2437 MHz [6] (20.0 dBm)
Band 2:
 * 5180 MHz [36] (20.0 dBm)
 * 5260 MHz [52] (20.0 dBm) (no IR, radar detection)
Band 4:
 * 5955 MHz [1] (disabled)
 * 5975 MHz [5] (12.0 dBm) (no IR)
 * 5995 MHz [9] (12.0 dBm) (passive scanning)
 * 6035 MHz [17] (12.0 dBm)
 * 6055 MHz [21] (12.0 dBm) (no IR)
 * 6075 MHz [25] (disabled)
"""
ENABLED = {2412, 2437, 5180, 5260, 5975, 5995, 6035, 6055}
SIX_GHZ = {5975, 5995, 6035, 6055}
DISABLED = {5955, 6075}


def reported_radio(number, text=PHY_TEXT):
    """Use the actual inventory parser, not a fabricated band-only capability."""
    parsed = hardware.parse_iw_phy(text)
    return dict(helpers.radio(number, parsed["freqs"]), **parsed,
                band_availability=wifi_regulatory.parse_band_availability(text))


def completed_requests(test):
    requests = {row["radio_id"]: set(row["scan_freqs"]) for row in test.cycle()
                if row.get("scan_policy") == "selected-bands"}
    # These are shares with a matching completion callback, not just a proposed allocation.
    shares = {}
    for identity, frequencies in requests.items():
        receipt = test.subject.members[identity].receipt
        assert receipt is not None and frequencies <= set(receipt[2])
        shares[identity] = set(receipt[2])
    return shares


@pytest.mark.parametrize("mode", ["auto", "popular", "coordinated"])
def test_single_triband_usb_retains_all_enabled_six_ghz_with_internal_internet(make, mode):
    original = [deepcopy(helpers.INTERNAL), reported_radio(1)]
    test = make(original, cfg={"wifi_channel_priority": mode})
    test.settle(internal=False)
    requests = completed_requests(test)
    assert requests == {original[1]["radio_id"]: ENABLED}
    assert SIX_GHZ <= next(iter(requests.values()))
    assert not DISABLED.intersection(*requests.values())
    assert not test.subject.uncovered
    assert test.subject.status["internal_scan_independent_count"] == 1
    internal = next(row for row in test.sources() if row.get("external") is False)
    assert internal["connected"] and internal["default_route"]
    assert "scan_freqs" not in internal and "scan_plan" not in internal
    assert not any(proxy.iface == "wlan0" for proxy in helpers.Proxy.instances)
    assert test.adapters == original


@pytest.mark.parametrize("mode", ["auto", "popular", "coordinated"])
def test_two_triband_usb_requests_partition_enabled_channels_including_passive_six_ghz(make, mode):
    test = make([helpers.INTERNAL, reported_radio(1), reported_radio(2)],
                cfg={"wifi_channel_priority": mode})
    test.settle(internal=False)
    requests = completed_requests(test)
    assert len(requests) == 2
    first, second = requests.values()
    assert first and second and not first.intersection(second)
    assert first.union(second) == ENABLED
    assert not DISABLED.intersection(first | second)
    assert SIX_GHZ <= first | second
    assert not test.subject.uncovered
    assert test.subject.status["internal_scan_independent_count"] == 1
    # No-IR and non-PSC channels are eligible, while the disabled channel is not.
    assert sum(5975 in share for share in requests.values()) == 1
    assert sum(5995 in share for share in requests.values()) == 1


def test_disabled_six_ghz_report_never_becomes_a_scan_assignment(make):
    text = PHY_TEXT
    for frequency in SIX_GHZ:
        line = next(line for line in text.splitlines() if "* %d MHz" % frequency in line)
        text = text.replace(line, line.split("]", 1)[0] + "] (disabled)")
    adapter = reported_radio(1, text)
    assert adapter["band_availability"]["six_ghz"] == "disabled"
    test = make([helpers.INTERNAL, adapter], cfg={"wifi_channel_priority": "auto"})
    test.settle(internal=False)
    assert completed_requests(test) == {adapter["radio_id"]: {2412, 2437, 5180, 5260}}
    assert not test.subject.uncovered
