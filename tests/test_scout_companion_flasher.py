"""The official Companion Scout target is distinct from both native-node families."""

import hashlib
import json
from pathlib import Path
import shutil
import struct

import pytest

from quartermaster.nodes import flasher
from tests.test_flasher import Rom, connected


def bundle(tmp_path):
    source = Path(flasher.SCOUT_COMPANION_MANIFEST)
    for path in source.parent.iterdir():
        shutil.copyfile(path, tmp_path / path.name)
    return tmp_path / source.name


def test_companion_bundle_matches_official_scout_release_and_application_identity():
    manifest, piece = flasher.load(flasher.SCOUT_COMPANION_MANIFEST)
    (merged, base), (app, offset) = flasher.checked_images(manifest, piece, "esp32c5")
    assert manifest["profile"] == "scout-companion" and manifest["version"] == "0.4.1"
    assert base == 0 and len(merged) == 4 * 1024 * 1024 and offset == 0x10000
    assert len(app) == 1506880 and merged[offset:offset + len(app)] == app
    assert hashlib.sha256(merged).hexdigest() == "8bd25a5e132ba8b775e30975cc941250419833a9da0414cef9774f98d51882af"
    assert hashlib.sha256(app).hexdigest() == "2c54a48f4138ff9b6b5d81b6a413674b059b75cfe521e8c635b74d1384e5bf90"
    assert app[80:112].split(b"\0")[0] == b"PINGEQUA-scout-cap"
    assert struct.unpack_from("<H", app, 12)[0] == flasher.C5_ID
    assert (Path(flasher.SCOUT_COMPANION_MANIFEST).parent / "LICENSE").read_text().startswith("MIT License")


def test_full_first_install_uses_detached_native_usb_image_and_verifies_it():
    rom = Rom()
    rom.flash[0x9000:0x9008] = b"settings"
    connected(rom).install(flasher.SCOUT_COMPANION_MANIFEST, "first")
    manifest, piece = flasher.load(flasher.SCOUT_COMPANION_MANIFEST)
    assert bytes(rom.flash) == piece("merged")[0]
    assert rom.booted and not rom.is_open
    assert [offset for _, offset in rom.begins] == [0]


@pytest.mark.parametrize("mode", ["update", "unknown"])
def test_companion_never_silently_updates_an_unknown_or_other_firmware_family(mode):
    rom = Rom()
    before = bytes(rom.flash)
    with pytest.raises(flasher.FlashError, match="explicit first install"):
        connected(rom).install(flasher.SCOUT_COMPANION_MANIFEST, mode)
    assert not rom.begins and bytes(rom.flash) == before


@pytest.mark.parametrize("size", [8, 16])
def test_scout_companion_refuses_other_flash_size_before_writing(size):
    rom = Rom(flash_mb=size)
    with pytest.raises(flasher.FlashError, match="requires a 4 MB"):
        connected(rom).install(flasher.SCOUT_COMPANION_MANIFEST)
    assert not rom.begins


def test_companion_refuses_non_native_usb():
    rom = Rom()
    with pytest.raises(flasher.FlashError, match=flasher.SCOUT_USB):
        connected(rom, native_usb=False).install(flasher.SCOUT_COMPANION_MANIFEST)
    assert not rom.begins


@pytest.mark.parametrize("field,value", [
    ("profile", "scout-gpio"), ("version", "0.4.0-rc"), ("project", "esp32-c5-companion"),
    ("source_commit", "unknown"), ("sync2w_version", True), ("sync2w_version", 3),
    ("gpio_transport", "scout-gpio-poll-v2"), ("transport", "gpio"),
    ("board", "stamp-c5"), ("install_modes", ["first", "update"]),
])
def test_companion_rejects_wrong_release_transport_and_board_metadata(tmp_path, field, value):
    path = bundle(tmp_path)
    data = json.loads(path.read_text())
    data[field] = value
    path.write_text(json.dumps(data))
    with pytest.raises(flasher.FlashError, match=flasher.DAMAGED):
        selected, piece = flasher.load(path)
        flasher.checked_images(selected, piece, "esp32c5")


@pytest.mark.parametrize("offset,replacement", [
    (48, b"0.4.0-rc"), (80, b"quartermaster-node"), (80, b"PINGEQUA-devkit-c5"),
])
def test_relabelled_or_old_image_is_rejected_even_when_file_hashes_match(tmp_path, offset, replacement):
    path = bundle(tmp_path)
    data = json.loads(path.read_text())
    chip = data["chips"]["esp32c5"]
    image_path = tmp_path / chip["merged"]["file"]
    merged = bytearray(image_path.read_bytes())
    start = chip["app"]["offset"]
    merged[start + offset:start + offset + 32] = replacement.ljust(32, b"\0")
    image_path.write_bytes(merged)
    chip["merged"]["sha256"] = hashlib.sha256(merged).hexdigest()
    chip["app"]["sha256"] = hashlib.sha256(merged[start:start + chip["app"]["size"]]).hexdigest()
    path.write_text(json.dumps(data))
    selected, piece = flasher.load(path)
    with pytest.raises(flasher.FlashError, match=flasher.DAMAGED):
        flasher.checked_images(selected, piece, "esp32c5")


def test_scout_companion_project_cannot_be_labelled_as_a_standard_node(tmp_path):
    path = bundle(tmp_path)
    data = json.loads(path.read_text())
    data["profile"] = "standard"
    path.write_text(json.dumps(data))
    selected, piece = flasher.load(path)
    with pytest.raises(flasher.FlashError, match=flasher.DAMAGED):
        flasher.checked_images(selected, piece, "esp32c5")
