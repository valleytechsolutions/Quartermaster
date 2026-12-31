"""Packaged receive helpers match their source and ABI without touching radios."""

import hashlib
import json
import os
from pathlib import Path
import sys

import pytest

from quartermaster.system import receive_demod


@pytest.mark.parametrize("machine,bits,expected", [
    ("armv7l", 32, "armv7l"), ("armv8l", 32, "armv7l"),
    ("aarch64", 64, "aarch64"), ("aarch64", 32, "armv7l"),
    ("x86_64", 64, "x86_64"), ("AMD64", 64, "x86_64"),
])
def test_helper_matches_userland_abi(machine, bits, expected):
    assert receive_demod.architecture(machine, bits) == expected


@pytest.mark.parametrize("machine,bits", [("armv6l", 32), ("x86_64", 32), ("mips", 64), ("aarch64", 16)])
def test_unsupported_abi_is_reported_without_fallback(machine, bits):
    with pytest.raises(ValueError, match="matching Quartermaster package"):
        receive_demod.architecture(machine, bits)


@pytest.fixture
def helper(tmp_path):
    source = tmp_path / "receive_demod.c"
    source.write_bytes(b"/* fixture source */\n")
    root = tmp_path / "assets"
    binary = root / "x86_64/receive-demod"
    binary.parent.mkdir(parents=True)
    raw = bytearray(64)
    raw[:6] = b"\x7fELF\x02\x01"
    raw[18:20] = (62).to_bytes(2, "little")
    binary.write_bytes(raw)
    binary.chmod(0o755)
    manifest = {"schema": 1, "protocol": receive_demod.PROTOCOL,
                "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                "targets": {"x86_64": {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}}}
    (root / "manifest.json").write_text(json.dumps(manifest))
    return root, source, binary


def resolve_fixture(helper):
    root, source, _ = helper
    return receive_demod.resolve(root=root, source=source, machine="x86_64", bits=64)


def test_resolution_never_launches_or_compiles(helper, monkeypatch):
    import subprocess
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("must not launch"))
    assert resolve_fixture(helper) == helper[2]


@pytest.mark.parametrize("member", ["source", "binary", "manifest"])
def test_cached_resolution_rejects_replaced_content(helper, member):
    assert resolve_fixture(helper) == helper[2]
    root, source, binary = helper
    target = {"source": source, "binary": binary, "manifest": root / "manifest.json"}[member]
    target.write_bytes(target.read_bytes() + b"x")
    with pytest.raises(ValueError, match="unavailable"):
        resolve_fixture(helper)


def test_wrong_elf_machine_rejected_even_with_matching_hash(helper):
    root, _, binary = helper
    raw = bytearray(binary.read_bytes())
    raw[18:20] = (183).to_bytes(2, "little")
    binary.write_bytes(raw)
    path = root / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest["targets"]["x86_64"]["sha256"] = hashlib.sha256(raw).hexdigest()
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="unavailable"):
        resolve_fixture(helper)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux execute permissions and symlinks")
def test_non_executable_or_redirected_helper_rejected(helper):
    root, source, binary = helper
    binary.chmod(0o644)
    with pytest.raises(ValueError):
        resolve_fixture(helper)
    binary.chmod(0o755)
    moved = root / "moved"
    os.rename(binary.parent, moved)
    binary.parent.symlink_to(moved, target_is_directory=True)
    with pytest.raises(ValueError):
        receive_demod.resolve(root=root, source=source, machine="x86_64", bits=64)


def test_source_hash_is_portable_across_text_line_endings(helper):
    helper[1].write_bytes(helper[1].read_bytes().replace(b"\n", b"\r\n"))
    assert resolve_fixture(helper) == helper[2]


def test_sdr_helper_source_is_in_python_package_data():
    import tomllib
    project = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text())
    assert "sdr/native/receive_demod.c" in project["tool"]["setuptools"]["package-data"]["quartermaster"]


def test_packaging_requires_all_abis_not_only_the_build_host(helper):
    with pytest.raises(ValueError, match="unavailable"):
        receive_demod.validate_package(root=helper[0], source=helper[1])


def test_shipped_helpers_match_source_and_all_supported_abis():
    paths = receive_demod.validate_package()
    assert {path.parent.name for path in paths} == set(receive_demod.MACHINES)
