"""Receiver selection never opens hardware or silently chooses another receiver."""
import json
from types import SimpleNamespace
import pytest
from quartermaster.sdr import listen, listen_devices as devices
from quartermaster.system import config, sticks


def rtl(serial="12345678", **extra):
    return dict(kind="rtl", port="1-2", index=0, serial=serial, label="RTL-SDR", **extra)


def hackrf(pro=False):
    return dict(kind="hackrf", port="1-3", serial="1"*32, label="HackRF Pro" if pro else "HackRF One", pro=pro)


def test_passive_inventory_recognizes_distinct_hf_models():
    facts = {str(n): sticks.Stick(str(n), "0bda:2838", "RTLSDRBlog", model, str(n+10), "")
             for n, model in enumerate(("Blog V3", "Blog V4", "Blog V4L"))}
    app = SimpleNamespace(hw=SimpleNamespace(sdr=[dict(port=p) for p in facts], hackrfs=[hackrf(True)]))
    found = devices.inventory(app, facts)
    assert [d["label"] for d in found] == ["RTLSDRBlog Blog V3", "RTL-SDR Blog V4", "RTL-SDR Blog V4L (Lite)", "HackRF Pro"]
    assert found[0]["v3"] and found[1]["v4"] and found[2]["v4l"] and found[3]["pro"]


def test_selection_is_explicit_if_more_than_one_and_never_falls_back():
    a, b = rtl(), hackrf()
    assert devices.select([a]) == a
    with pytest.raises(ValueError, match="Choose"):
        devices.select([a, b])
    assert devices.select([a, b], devices.key(b)) == b
    with pytest.raises(ValueError, match="not connected"):
        devices.select([a], devices.key(b))
    with pytest.raises(ValueError, match="Choose"):
        devices.select([b, b], devices.key(b))


@pytest.mark.parametrize("serial", ["", "1", "00000001", "shared", "bad serial"])
def test_multiple_rtl_devices_require_unambiguous_identity(serial):
    a, b = rtl(serial), dict(rtl("shared"), port="1-4", index=1)
    with pytest.raises(ValueError):
        devices.select([a, b], devices.key(a))


@pytest.mark.parametrize("device,hf,low", [(rtl(), "auto", 24_000_000), (rtl(v4=True), "auto", 500_000),
    (rtl(v4l=True), "auto", 500_000), (rtl(v3=True), "auto", 24_000_000),
    (rtl(v3=True), "direct", 500_000), (hackrf(), "auto", 1_000_000), (hackrf(True), "auto", 100_000)])
def test_receiver_limits_and_am_broadcast_follow_capability(device, hf, low):
    assert devices.limits(device, hf)[0] == low
    with pytest.raises(ValueError):
        devices.validate(device, low-1, hf)
    devices.validate(device, low, hf)
    presets = {p.key: p for p in devices.presets("US", device, hf)}
    assert "air" in presets and "fm" in presets
    assert ("amradio" in presets) == (low < 24_000_000)
    if "amradio" in presets:
        assert presets["amradio"].low >= low and presets["amradio"].step == 10000
        assert presets["amradio"].mode == listen.AM


def test_nine_khz_regions_and_selected_device_persist_without_other_setting_changes(tmp_path):
    band = next(p for p in devices.presets("DE", hackrf(True)) if p.key == "amradio")
    assert (band.low, band.high, band.step) == (531000, 1602000, 9000)
    path = tmp_path/"config.json"
    data = {"listen_receiver": devices.key(hackrf(True)), "listen_hz": 999000, "listen_mode": "am",
            "listen_step": 9000, "listen_hackrf_gain": 48, "deep_scan": True}
    path.write_text(json.dumps(data))
    loaded = config.load(path)
    for key in data:
        assert loaded[key] == data[key]


@pytest.mark.parametrize("receiver,hz,mode,hf,gain", [
    ("", 999_000, "am", "auto", 48),
    ("", 2_400_000_000, "nfm", "auto", 64),
    (devices.key(hackrf(True)), 999_000, "am", "auto", 80),
    (devices.key(rtl(v3=True)), 999_000, "am", "direct", 32),
])
def test_listen_receiver_and_extended_tune_survive_real_save_reload(tmp_path, receiver, hz, mode, hf, gain):
    path = tmp_path / "config.json"
    cfg = config.load(path)
    cfg.update(listen_receiver=receiver, listen_hz=hz, listen_mode=mode, listen_hf=hf,
               listen_hackrf_gain=gain, deep_scan=True)
    expected = {key: cfg[key] for key in ("listen_receiver", "listen_hz", "listen_mode", "listen_hf",
                                         "listen_hackrf_gain", "deep_scan", "wifi_channel_priority", "gps_source")}
    for _ in range(2):
        config.save(cfg, path)
        cfg = config.load(path)
        assert {key: cfg[key] for key in expected} == expected


@pytest.mark.parametrize("hz", [999_000, 2_400_000_000])
def test_saved_automatic_receiver_frequency_still_requires_current_hardware_support(tmp_path, hz):
    path = tmp_path / "config.json"
    config.save(dict(config.load(path), listen_receiver="", listen_hz=hz), path)
    cfg = config.load(path)
    assert cfg["listen_hz"] == hz and cfg["listen_receiver"] == ""
    capable = devices.select([hackrf(True)], cfg["listen_receiver"])
    devices.validate(capable, cfg["listen_hz"])
    ordinary_rtl = devices.select([rtl()], cfg["listen_receiver"])
    with pytest.raises(ValueError):
        devices.validate(ordinary_rtl, cfg["listen_hz"])


@pytest.mark.parametrize("hz", [True, 999_000.0, -1, 99_999, 6_000_000_001])
def test_extended_saved_frequency_rejects_invalid_values(tmp_path, hz):
    path = tmp_path / "config.json"
    config.save(dict(config.load(path), listen_receiver="", listen_hz=hz), path)
    assert config.load(path)["listen_hz"] == 0


def test_direct_sampling_is_explicit_q_branch_and_not_applied_above_hf():
    request = listen.Want(1_000_000, "am", -1, 0, "12345678", True)
    assert listen.command("rtl_fm", request)[-3:] == ["-E", "direct2", "-"]
    assert "direct2" not in listen.command("rtl_fm", request._replace(hz=121500000))
    assert "direct2" not in listen.command("rtl_fm", request._replace(direct=False))


def test_q_branch_capability_is_checked_once_before_first_hf_open(tmp_path, monkeypatch):
    from quartermaster.aircraft import hackrf as transport
    probes, opened = [], []
    def probe(argv, *args):
        probes.append(argv)
        return "direct: I branch; direct2: Q branch"
    monkeypatch.setattr(transport, "_capture", probe)
    hold = SimpleNamespace(broker=SimpleNamespace(launcher=None), stopping=lambda: False,
                           find=lambda name: None, spawn=lambda argv, **kwargs: opened.append(argv))
    want = listen.Want(1_000_000, "am", -1, 0, "12345678", True)
    session = listen.Session(want)
    session._spawn_radio(hold, "rtl_fm", want, tmp_path/"stderr")
    session._spawn_radio(hold, "rtl_fm", want._replace(hz=1100000), tmp_path/"stderr")
    assert probes == [["rtl_fm", "-h"]] and len(opened) == 2
    assert all("direct2" in argv for argv in opened)
    monkeypatch.setattr(transport, "_capture", lambda *args: "direct: I branch only")
    with pytest.raises(ValueError, match="Q-branch"):
        session._spawn_radio(hold, "old-rtl_fm", want, tmp_path/"stderr")
    assert len(opened) == 2
