"""An optional receiver runtime must not mix libraries or mutate the running host."""

import io
import os
from pathlib import Path
import tarfile

import pytest

from tools import build_rtl_runtime as build


@pytest.fixture
def staged(tmp_path, monkeypatch):
    root = tmp_path / "runtime"
    (root / "lib").mkdir(parents=True)
    (root / "bin").mkdir()
    (root / "lib/librtlsdr.so.0").write_bytes(b"\0".join(build.MARKERS))
    for tool in build.TOOLS:
        path = root / "bin" / tool
        path.write_bytes(b"reviewed fixture ELF")
        path.chmod(0o755)
    # Windows hosts do not mark a fixture with no .exe extension executable.
    monkeypatch.setattr(build.os, "access", lambda path, mode: Path(path).is_file())
    return root


class Inspector:
    def __init__(self, root, *, library=None, dynamic=None, help_text=None):
        self.root = root
        self.library = root / "lib/librtlsdr.so.0" if library is None else library
        self.dynamic = ("0x1 (NEEDED) Shared library: [librtlsdr.so.0]\n"
                        "0xf (RPATH) Library rpath: [$ORIGIN/../lib]\n") if dynamic is None else dynamic
        self.help_text, self.calls = help_text, []

    def __call__(self, argv, **options):
        argv = [str(word) for word in argv]
        self.calls.append((argv, options))
        if argv[0] == "readelf":
            return self.dynamic
        if argv[0] == "ldd":
            return "librtlsdr.so.0 => %s (0x123abc)\nlibc.so.6 => /lib/libc.so.6 (0x456def)\n" % self.library
        assert argv[1:] == ["-h"], "Never enumerate or open an attached receiver in validation"
        if self.help_text is not None:
            return self.help_text
        name = Path(argv[0]).name
        heading = "Usage:" if name == "rtl_test" else "Use:"
        return "%s, a receiver tool\n%s\t%s [options]\n" % (name, heading, name)


def test_verification_checks_the_actual_library_for_every_application_tool(staged):
    inspector = Inspector(staged)
    report = build.verify_runtime(staged, env={}, command=inspector)
    assert report["radio_tested"] is False
    assert report["source_commit"] == build.COMMIT
    assert set(report["tools"]) == {"rtl_fm", "rtl_test", "rtl_adsb", "rtl_power"}
    assert len(inspector.calls) == 12
    assert all("-h" in argv for argv, _ in inspector.calls if Path(argv[0]).name in build.TOOLS)


def test_succeeding_help_does_not_hide_a_system_library(staged):
    inspector = Inspector(staged, library=Path("/usr/lib/librtlsdr.so.0"))
    with pytest.raises(ValueError, match="different RTL-SDR library"):
        build.verify_runtime(staged, env={}, command=inspector)
    assert not any(argv[-1] == "-h" for argv, _ in inspector.calls)


@pytest.mark.parametrize("dynamic", [
    "(NEEDED) [librtlsdr.so.0]\n(RUNPATH) [$ORIGIN/../lib]",
    "(NEEDED) [librtlsdr.so.0]\n(RPATH) [/usr/local/lib]",
    "(NEEDED) [another-library.so]\n(RPATH) [$ORIGIN/../lib]",
])
def test_wrong_dependency_search_order_is_rejected_before_execution(staged, dynamic):
    inspector = Inspector(staged, dynamic=dynamic)
    with pytest.raises(ValueError):
        build.verify_runtime(staged, env={}, command=inspector)
    assert len(inspector.calls) == 1


@pytest.mark.parametrize("name", ["LD_LIBRARY_PATH", "LD_PRELOAD", "LD_AUDIT", "DESTDIR"])
def test_validation_refuses_an_inherited_library_override(staged, name):
    inspector = Inspector(staged)
    with pytest.raises(ValueError, match=name):
        build.verify_runtime(staged, env={name: "/elsewhere"}, command=inspector)
    assert inspector.calls == []


def test_v4_only_library_cannot_be_certified_as_v4l(staged):
    (staged / "lib/librtlsdr.so.0").write_bytes(build.MARKERS[0])
    inspector = Inspector(staged)
    with pytest.raises(ValueError, match="V4 and V4L"):
        build.verify_runtime(staged, env={}, command=inspector)
    assert inspector.calls == []


def test_partial_runtime_cannot_pass(staged):
    (staged / "bin/rtl_power").unlink()
    with pytest.raises(ValueError, match="rtl_power"):
        build.verify_runtime(staged, env={}, command=Inspector(staged))


def test_unexpected_device_activity_in_help_is_not_success(staged):
    inspector = Inspector(staged, help_text="Usage: rtl_fm\nUsing device 0\n")
    with pytest.raises(ValueError, match="offline help"):
        build.verify_runtime(staged, env={}, command=inspector)


@pytest.mark.parametrize("entry,kind", [("../escape", tarfile.REGTYPE), ("/escape", tarfile.REGTYPE),
                                        ("link", tarfile.SYMTYPE), ("pipe", tarfile.FIFOTYPE)])
def test_source_archive_rejects_entries_outside_the_reviewed_regular_tree(tmp_path, entry, kind):
    archive = tmp_path / "source.tar"
    with tarfile.open(archive, "w") as made:
        item = tarfile.TarInfo(entry)
        item.type = kind
        item.size = 0
        item.linkname = "../escape"
        made.addfile(item, io.BytesIO())
    with pytest.raises(ValueError, match="Unexpected entry"):
        build.extract_source(archive, tmp_path / "source")
    assert not (tmp_path / "escape").exists()


@pytest.mark.parametrize("revision,status,expected", [
    ("a" * 40, "", "reviewed commit"), (build.COMMIT, " M src/librtlsdr.c", "checkout has changes")])
def test_unreviewed_source_never_creates_a_build_or_staging_directory(tmp_path, monkeypatch,
                                                                    revision, status, expected):
    monkeypatch.setattr(build.platform, "system", lambda: "Linux")
    monkeypatch.setattr(os, "geteuid", lambda: 1000, raising=False)
    monkeypatch.setattr(build, "clean_environment", lambda: {})
    calls = []

    def inspect(argv, **options):
        calls.append(argv)
        assert argv[0] == "git"
        return revision if "rev-parse" in argv else status

    with pytest.raises(ValueError, match=expected):
        build.build(tmp_path / "source", tmp_path / "output", command=inspect)
    assert not (tmp_path / "output").exists()
    assert all("archive" not in argv for argv in calls)


def test_builder_refuses_privileged_execution(tmp_path, monkeypatch):
    monkeypatch.setattr(build.platform, "system", lambda: "Linux")
    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
    with pytest.raises(ValueError, match="without sudo"):
        build.build(tmp_path / "source", tmp_path / "output")
    assert not (tmp_path / "output").exists()
