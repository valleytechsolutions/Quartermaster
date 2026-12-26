"""Country and band explanations never change channel eligibility or control radios."""

from types import SimpleNamespace

import pytest

from quartermaster.system import hardware, wifi_regulatory as regulatory


PHY_TEXT = """Wiphy phy4
Band 1:
 * 2412 MHz [1] (20.0 dBm)
Band 2:
 * 5180 MHz [36] (20.0 dBm) (no IR)
Band 4:
 * 5955 MHz [1] (disabled)
 * 5975 MHz [5] (12.0 dBm) (no IR)
 * 5995 MHz [9] (12.0 dBm) (passive scanning)
"""


def test_enabled_no_ir_and_disabled_channels_remain_distinct():
    found = regulatory.parse_band_availability(PHY_TEXT)
    assert found == {"state": "known", "enabled_counts": {"2.4": 1, "5": 1, "6": 2},
                     "disabled_counts": {"2.4": 0, "5": 0, "6": 1}, "six_ghz": "enabled"}
    # The existing authority is unchanged; diagnostics do not add the disabled channel.
    assert hardware.parse_iw_phy(PHY_TEXT)["freqs"] == [2412, 5180, 5975, 5995]


def test_only_disabled_six_ghz_is_not_unreported_or_enabled():
    found = regulatory.parse_band_availability(PHY_TEXT.split(" * 5975")[0])
    assert found["six_ghz"] == "disabled" and found["disabled_counts"]["6"] == 1
    assert found["enabled_counts"]["6"] == 0


def test_absent_six_ghz_does_not_infer_chipset_capability():
    found = regulatory.parse_band_availability(PHY_TEXT.split("Band 4:")[0])
    assert found["state"] == "known" and found["six_ghz"] == "unreported"


@pytest.mark.parametrize("text", ["", None, "probe failed", "Band 4:\nnot a frequency",
    "x" * (regulatory.MAX_TEXT + 1), PHY_TEXT + " * 5975 MHz [5] (disabled)"])
def test_unreadable_incomplete_or_conflicting_band_data_is_unknown(text):
    assert regulatory.parse_band_availability(text) == regulatory.unknown_bands()


def test_failed_probe_and_oversized_frequency_inventory_are_unknown():
    assert regulatory.parse_band_availability(PHY_TEXT, probe_ok=False) == regulatory.unknown_bands()
    many = "Band 4:\n" + "\n".join(" * %d MHz [1] (20.0 dBm)" % f for f in range(5955, 6600))
    assert regulatory.parse_band_availability(many) == regulatory.unknown_bands()


def test_duplicate_frequency_is_counted_once():
    found = regulatory.parse_band_availability(PHY_TEXT + " * 5975 MHz [5] (12 dBm) (no IR)\n")
    assert found["enabled_counts"]["6"] == 2


def test_per_phy_country_takes_precedence_and_world_remains_a_marker():
    report = regulatory.parse_regulatory("global\ncountry US: DFS-FCC\n"
                                         "phy#4 (self-managed)\ncountry 00: DFS-UNSET\n")
    assert regulatory.select_regulatory(report, "phy4") == {
        "state": "known", "country": "00", "source": "phy", "self_managed": True}
    assert regulatory.select_regulatory(report, "phy5") == {
        "state": "known", "country": "US", "source": "global", "self_managed": False}


@pytest.mark.parametrize("suffix", ["", "country not-a-country: DFS-UNSET\n",
                                    "country DE: DFS-ETSI\ncountry US: DFS-FCC\n"])
def test_unknown_or_ambiguous_explicit_phy_never_inherits_global(suffix):
    report = regulatory.parse_regulatory("global\ncountry US: DFS-FCC\nphy#4 (self-managed)\n" + suffix)
    found = regulatory.select_regulatory(report, "phy4")
    assert found == {"state": "unknown", "country": "", "source": "phy", "self_managed": True}


def test_unknown_global_does_not_erase_a_known_phy():
    report = regulatory.parse_regulatory("global\nphy#4\ncountry GB: DFS-ETSI\n")
    assert regulatory.select_regulatory(report, "phy4")["country"] == "GB"
    assert regulatory.select_regulatory(report, "phy5")["state"] == "unknown"
    assert regulatory.select_regulatory(report, "not-a-phy")["state"] == "unknown"


@pytest.mark.parametrize("text", [None, "x" * (regulatory.MAX_TEXT + 1),
    "global\ncountry US: DFS-FCC\n" + "".join("phy#%d\ncountry US: DFS-FCC\n" % n
                                             for n in range(regulatory.MAX_PHYS + 1))])
def test_oversized_regulatory_report_is_bounded_unknown(text):
    report = regulatory.parse_regulatory(text)
    assert report["phys"] == {} and report["global"]["state"] == "unknown"


def cache_fixture():
    jobs, calls, now, response = [], [], [0.0], ["global\ncountry US: DFS-FCC\n"]

    def runner(command, **options):
        calls.append((command, options))
        if isinstance(response[0], Exception):
            raise response[0]
        return SimpleNamespace(returncode=0, stdout=response[0])

    def thread_factory(**options):
        assert options["daemon"] is True and options["name"] == "wifi-regulatory"
        return SimpleNamespace(start=lambda: jobs.append(options["target"]))

    cache = regulatory.RegulatoryCache(runner=runner, clock=lambda: now[0], thread_factory=thread_factory)
    return cache, jobs, calls, now, response


def test_cache_never_runs_subprocess_on_caller_and_is_shared_by_all_phys():
    cache, jobs, calls, now, _ = cache_fixture()
    assert cache.snapshot("phy0")["state"] == "unknown"
    for number in range(100):
        cache.snapshot("phy%d" % number)
    assert len(jobs) == 1 and not calls
    jobs.pop()()
    assert len(calls) == 1
    command, options = calls[0]
    assert command == ["iw", "reg", "get"] and options["timeout"] == 2.0 and options["check"] is False
    found = cache.snapshot("phy0")
    found["country"] = "CA"
    now[0] = 59.9
    assert cache.snapshot("phy1")["country"] == "US" and not jobs
    assert cache.report["phys"] == {}  # No cache entry is allocated for each query identity.


def test_failed_refresh_clears_current_domain_and_retries_at_most_once_a_minute():
    cache, jobs, calls, now, response = cache_fixture()
    cache.snapshot("phy4")
    jobs.pop()()
    assert cache.snapshot("phy4")["country"] == "US"
    now[0] = 60.0
    assert cache.snapshot("phy4")["state"] == "unknown"
    response[0] = OSError("synthetic failure")
    jobs.pop()()
    assert cache.snapshot("phy4")["state"] == "unknown"
    now[0] = 119.9
    for _ in range(10):
        assert cache.snapshot("phy4")["state"] == "unknown"
    assert len(calls) == 2 and not jobs
    now[0] = 120.0
    cache.snapshot("phy4")
    assert len(jobs) == 1


def test_slow_worker_never_launches_a_second_query_or_returns_expired_data():
    cache, jobs, calls, now, _ = cache_fixture()
    cache.snapshot("phy4")
    now[0] = 3600.0
    assert cache.snapshot("phy4")["state"] == "unknown"
    assert len(jobs) == 1 and not calls


@pytest.fixture
def radio_inventory(tmp_path, monkeypatch):
    base = tmp_path / "net" / "wlan1" / "phy80211"
    base.mkdir(parents=True)
    (base / "name").write_text("phy4\n")
    calls, now = [], [0.0]

    def runner(command, **options):
        calls.append(command)
        return SimpleNamespace(returncode=0, stdout=PHY_TEXT)

    hardware._phy_info.clear()
    monkeypatch.setattr(hardware.subprocess, "run", runner)
    monkeypatch.setattr(hardware.shutil, "which", lambda name: "/usr/sbin/" + name)
    monkeypatch.setattr(hardware.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(hardware.wifi_adapters, "__defaults__", (tmp_path / "net", runner))
    monkeypatch.setattr(regulatory, "snapshot", lambda phy: regulatory._unknown_domain())
    yield calls, now, tmp_path / "net"
    hardware._phy_info.clear()


def test_hardware_attaches_explanations_without_changing_frequency_selection(radio_inventory, monkeypatch):
    asked, _, _ = radio_inventory
    monkeypatch.setattr(regulatory, "snapshot", lambda phy: {
        "state": "known", "country": "00", "source": "phy", "self_managed": True})
    row = hardware.wifi_adapters()[0]
    assert len(asked) == 1 and row["freqs"] == [2412, 5180, 5975, 5995]
    assert row["band_availability"]["six_ghz"] == "enabled"
    assert row["wifi_regulatory"]["country"] == "00"
    row["band_availability"]["enabled_counts"]["6"] = 999
    assert hardware.wifi_adapters()[0]["band_availability"]["enabled_counts"]["6"] == 2


def test_failed_phy_refresh_reports_unknown_but_preserves_existing_scan_capabilities(radio_inventory, monkeypatch):
    _, now, sys_net = radio_inventory
    previous = hardware.wifi_adapters()[0]
    assert previous["band_availability"]["six_ghz"] == "enabled"

    def failed(*_, **__):
        raise hardware.subprocess.TimeoutExpired(["iw"], 5)

    monkeypatch.setattr(hardware.subprocess, "run", failed)
    monkeypatch.setattr(hardware.wifi_adapters, "__defaults__", (sys_net, failed))
    now[0] += hardware.PHY_INFO_SECONDS
    current = hardware.wifi_adapters()[0]
    assert current["freqs"] == previous["freqs"] and current["bands"] == previous["bands"]
    assert current["band_availability"] == regulatory.unknown_bands()
