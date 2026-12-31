import json

import pytest

from tools import pi_aio_setup


@pytest.mark.parametrize("display", pi_aio_setup.PROFILES)
def test_planning_never_activates_or_attests_to_wiring(display):
    result = pi_aio_setup.plan(display, model="Raspberry Pi 5 Model B Rev 1.0\0")
    assert result["activation_allowed"] is False
    assert result["profile_template"]["selected"] is False
    assert result["profile_template"]["wiring_confirmed"] is False
    assert result["profile_template"]["tcxo_voltage"] == 1.8
    assert result["display_gpio_bcm"] == {"dc": 4, "rst": 27, "backlight": 12}
    assert {row["check"]: row["state"] for row in result["checks"]}["board"] == "matched"


@pytest.mark.parametrize("display", ("cardputer", "r36max", "desktop", "st7735"))
def test_non_diy_display_rejected(display):
    with pytest.raises(ValueError, match="DIY"):
        pi_aio_setup.plan(display)


def test_existing_config_conflicts_are_reported_without_rewriting():
    config = "[all]\ninclude extra.txt\ndtoverlay=spi0-2cs\ndtoverlay=pps-gpio,gpiopin=6\n"
    cmdline = "console=serial0,115200 console=tty1 root=PARTUUID=example quiet"
    gpsd = 'DEVICES="/dev/ttyUSB0"\nDEVICES="/dev/ttyAMA0"\n'
    result = pi_aio_setup.plan("st7735-128", model="Raspberry Pi 4 Model B Rev 1.4",
                              boot_config=config, cmdline=cmdline, gpsd=gpsd)
    states = {row["check"]: row["state"] for row in result["checks"]}
    assert states["board"] == "conflict"
    assert states["boot scope"] == "review"
    assert states["pin ownership"] == "conflict"
    assert states["GPS console"] == "conflict"
    assert states["gpsd duplicates"] == "conflict"
    assert result["gps_console_tokens_to_remove"] == ["console=serial0,115200"]
    assert "PARTUUID" not in json.dumps(result)
    assert "extra.txt" not in json.dumps(result)


def test_a_complete_preview_still_requires_physical_acceptance():
    result = pi_aio_setup.plan("st7789-240", model="Raspberry Pi 5 Model B Rev 1.0",
                              boot_config="\n".join(pi_aio_setup.BOOT_LINES),
                              cmdline="console=tty1 root=LABEL=rootfs quiet\n",
                              gpsd="\n".join(pi_aio_setup.GPSD_LINES))
    assert all(row["state"] not in ("conflict", "missing", "unchecked") for row in result["checks"])
    assert result["activation_allowed"] is False
    assert result["before_activation"]


def test_parameterized_and_conditional_overlays_need_review():
    result = pi_aio_setup.plan("st7735-128", boot_config="[none]\ndtoverlay=spi0-1cs,cs0_pin=7\n")
    states = {row["check"]: row["state"] for row in result["checks"]}
    assert states["boot scope"] == states["other overlays"] == "review"
    assert states["dtoverlay=spi0-1cs"] == "missing"


def test_cli_reads_copies_and_leaves_them_unchanged(tmp_path, capsys):
    sources = {"--model-file": b"Raspberry Pi 5 Model B Rev 1.0\0", "--boot-config": b"dtparam=spi=on\n",
               "--cmdline": b"console=tty1 root=LABEL=rootfs\n", "--gpsd-defaults": b'DEVICES=""\n'}
    arguments = ["--display", "st7735-128"]
    files = {}
    for index, (flag, data) in enumerate(sources.items()):
        path = tmp_path / str(index)
        path.write_bytes(data)
        files[path] = data
        arguments.extend([flag, str(path)])
    assert pi_aio_setup.main(arguments) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["mode"] == "read-only plan"
    assert len(report["input_text_sha256"]) == 4
    assert {path: path.read_bytes() for path in tmp_path.iterdir()} == files


def test_cli_has_no_apply_switch(capsys):
    with pytest.raises(SystemExit) as error:
        pi_aio_setup.main(["--display", "st7735-128", "--apply"])
    assert error.value.code == 2
    assert "unrecognized arguments" in capsys.readouterr().err


def test_input_size_is_bounded(tmp_path):
    path = tmp_path / "too-large"
    path.write_bytes(b"x" * (pi_aio_setup.MAX_SOURCE_BYTES + 1))
    with pytest.raises(ValueError, match="1 MiB"):
        pi_aio_setup._read(path)


def test_non_file_inputs_are_not_opened(tmp_path):
    with pytest.raises(ValueError, match="regular configuration file"):
        pi_aio_setup._read(tmp_path)
