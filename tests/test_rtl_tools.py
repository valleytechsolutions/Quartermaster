"""A receiver check and reception must use the same explicitly selected runtime."""

import hashlib
import json
import os

import pytest

from quartermaster.aircraft import adsb
from quartermaster.sdr import runner
from quartermaster.system import rtl_tools

RUNNER_FIND = runner.find


@pytest.fixture(autouse=True)
def clean_loader_environment(monkeypatch):
    """Matched-runtime cases use a clean loader; override cases opt in explicitly."""
    for name in rtl_tools.LOADER_OVERRIDES:
        monkeypatch.delenv(name, raising=False)


def runtime(tmp_path):
    prefix = tmp_path / "matched-runtime"
    (prefix / "bin").mkdir(parents=True)
    (prefix / "lib").mkdir()
    for name in rtl_tools.TOOLS:
        path = prefix / "bin" / name
        path.write_bytes(b"#!/bin/sh\nexit 1\n")
        path.chmod(0o755)
    library = prefix / "lib" / "librtlsdr.so.0.6.0"
    library.write_bytes(b"test library, never loaded")
    (prefix / "lib" / "librtlsdr.so.0").symlink_to(library.name)
    receipt = {"schema": 1, "source_commit": rtl_tools.SOURCE_COMMIT, "version": "2.0.3",
               "rpath": "$ORIGIN/../lib", "library_sha256": hashlib.sha256(library.read_bytes()).hexdigest(),
               "tools": {name: {"sha256": hashlib.sha256((prefix / "bin" / name).read_bytes()).hexdigest(),
                                 "library": "lib/" + library.name} for name in rtl_tools.TOOLS}}
    (prefix / "runtime.json").write_text(json.dumps(receipt))
    return prefix


def test_unconfigured_runtime_preserves_all_existing_tool_lookups():
    for name in (*rtl_tools.TOOLS, "pw-play", "hackrf_transfer"):
        assert rtl_tools.find(name, lambda name: "/existing/" + name, environ={}) == "/existing/" + name


def test_one_complete_runtime_is_selected_for_all_rtl_tools(tmp_path, monkeypatch):
    prefix = runtime(tmp_path)
    monkeypatch.setenv(rtl_tools.ENVIRONMENT, str(prefix))
    monkeypatch.setattr(runner.shutil, "which", lambda name: "/old/" + name)
    for name in rtl_tools.TOOLS:
        assert RUNNER_FIND(name) == str(prefix / "bin" / name)
    assert adsb.find_rtl_adsb(lambda name: "/old/" + name) == str(prefix / "bin" / "rtl_adsb")
    assert adsb.find_decoder(lambda name: "/old/" + name) == str(prefix / "bin" / "rtl_adsb")
    assert RUNNER_FIND("pw-play") == "/old/pw-play"
    assert adsb.find_hackrf_tools(lambda name: "/old/" + name).transfer == "/old/hackrf_transfer"


@pytest.mark.parametrize("missing", (*rtl_tools.TOOLS, "librtlsdr.so.0.6.0"))
def test_incomplete_runtime_never_mixes_with_system_tools(tmp_path, monkeypatch, missing):
    prefix = runtime(tmp_path)
    folder = "lib" if missing.startswith("lib") else "bin"
    (prefix / folder / missing).unlink()
    monkeypatch.setenv(rtl_tools.ENVIRONMENT, str(prefix))
    fallback = lambda name: "/system/" + name
    for name in rtl_tools.TOOLS:
        assert rtl_tools.find(name, fallback) is None
    assert adsb.find_rtl_adsb(fallback) == ""
    assert adsb.find_decoder(fallback) == ""


@pytest.mark.parametrize("value", ("", "relative/runtime", "bad\0path"))
def test_invalid_explicit_choice_does_not_silently_fallback(value):
    assert rtl_tools.find("rtl_fm", lambda name: "/system/" + name,
                          environ={rtl_tools.ENVIRONMENT: value}) is None


@pytest.mark.parametrize("name", ("rtl_fm", "librtlsdr.so.0"))
def test_external_symlinks_are_not_a_matched_runtime(tmp_path, name):
    prefix = runtime(tmp_path)
    outside = tmp_path / "outside"
    outside.write_bytes(b"unrelated version")
    outside.chmod(0o755)
    path = prefix / ("lib" if name.startswith("lib") else "bin") / name
    path.unlink()
    path.symlink_to(outside)
    assert rtl_tools.find("rtl_fm", lambda name: "/system/" + name,
                          environ={rtl_tools.ENVIRONMENT: str(prefix)}) is None


@pytest.mark.skipif(os.name == "nt", reason="Executable permission check is a Linux runtime requirement")
def test_non_executable_member_blocks_incomplete_activation(tmp_path):
    prefix = runtime(tmp_path)
    (prefix / "bin" / "rtl_test").chmod(0o644)
    assert rtl_tools.find("rtl_fm", environ={rtl_tools.ENVIRONMENT: str(prefix)}) is None


@pytest.mark.parametrize("override", rtl_tools.LOADER_OVERRIDES)
def test_loader_overrides_cannot_replace_the_verified_library(tmp_path, override):
    prefix = runtime(tmp_path)
    env = {rtl_tools.ENVIRONMENT: str(prefix), override: "/unrelated/library"}
    assert rtl_tools.find("rtl_fm", environ=env) is None
    assert rtl_tools.find("pw-play", lambda name: "/system/" + name, environ=env) == "/system/pw-play"


@pytest.mark.parametrize("member", ("bin/rtl_test", "lib/librtlsdr.so.0.6.0", "runtime.json"))
def test_modified_runtime_invalidates_cached_acceptance(tmp_path, member):
    prefix = runtime(tmp_path)
    env = {rtl_tools.ENVIRONMENT: str(prefix)}
    assert rtl_tools.find("rtl_fm", environ=env)
    (prefix / member).write_bytes(b"replacement from another installation")
    assert rtl_tools.find("rtl_fm", environ=env) is None


def test_unchanged_runtime_is_not_rehashed_on_status_refresh(tmp_path, monkeypatch):
    prefix = runtime(tmp_path)
    env = {rtl_tools.ENVIRONMENT: str(prefix)}
    assert rtl_tools.find("rtl_fm", environ=env)
    monkeypatch.setattr(rtl_tools, "_sha256", lambda path: pytest.fail("Unchanged runtime was hashed again"))
    assert rtl_tools.find("rtl_test", environ=env)


def test_transient_runtime_read_failure_can_retry_without_file_changes(tmp_path, monkeypatch):
    prefix = runtime(tmp_path)
    env = {rtl_tools.ENVIRONMENT: str(prefix)}
    original = rtl_tools._sha256
    attempts = []

    def read_once(path):
        attempts.append(path)
        if len(attempts) == 1:
            raise OSError("Temporary read failure")
        return original(path)

    monkeypatch.setattr(rtl_tools, "_sha256", read_once)
    assert rtl_tools.find("rtl_fm", environ=env) is None
    assert rtl_tools.find("rtl_fm", environ=env) == str(prefix / "bin" / "rtl_fm")


def test_oversized_runtime_member_is_rejected_before_hashing(tmp_path, monkeypatch):
    prefix = runtime(tmp_path)
    with (prefix / "bin" / "rtl_test").open("ab") as stream:
        stream.truncate(rtl_tools.MAX_MEMBER_BYTES + 1)
    monkeypatch.setattr(rtl_tools, "_sha256", lambda path: pytest.fail("Oversized member was hashed"))
    assert rtl_tools.find("rtl_fm", environ={rtl_tools.ENVIRONMENT: str(prefix)}) is None


@pytest.mark.parametrize("raw", (b"[]", b"null", b"x" * 16385, b"{}"))
def test_missing_or_invalid_receipt_never_selects_tools(tmp_path, raw):
    prefix = runtime(tmp_path)
    (prefix / "runtime.json").write_bytes(raw)
    assert rtl_tools.find("rtl_fm", environ={rtl_tools.ENVIRONMENT: str(prefix)}) is None


@pytest.mark.usefixtures("no_stray_radios")
def test_invalid_runtime_explains_why_listen_cannot_start(tmp_path, monkeypatch):
    from quartermaster.sdr import listen
    from tests.test_listen import Tools, session, start
    from tests.test_ui import wait_for

    tools = Tools()
    monkeypatch.setenv(rtl_tools.ENVIRONMENT, str(tmp_path / "missing-runtime"))
    stick, made, job = start(tmp_path, tools, session(tmp_path),
                             which=lambda name: None if name == "rtl_fm" else "/usr/bin/" + name)
    try:
        wait_for(lambda: job.over)
        assert job.error == rtl_tools.INVALID
        assert tools.radios == [] and tools.sinks == []
        assert not listen.recordings(tmp_path / "listen")
    finally:
        stick.close()
        tools.close()
