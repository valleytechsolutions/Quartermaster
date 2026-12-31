"""Recognize only the passive launcher parent of an installed cap handoff.

This is a process-name classification aid, not a hardware-owner exemption.
The planner must still inspect every process's descriptors and mappings. No
PID, path, command, or exemption can be supplied through the helper CLI or its
environment. Missing or changing evidence grants no exception.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import stat


APP = "/usr/share/APPLaunch/apps/quartermaster"
CLIENT = APP + "/tools/cap_profile_client.py"
HELPER = APP + "/tools/cap_profile_switch.py"
MODULE = APP + "/tools/cap_handoff_owner.py"
LAUNCHER = "/usr/share/APPLaunch/bin/quartermaster"
PYTHON = "/usr/bin/python3"
SUDO = "/usr/bin/sudo"
SHELL = "/usr/bin/dash"
TARGETS = ("scout", "lora")
ACTIONS = ("--select", "--activate", "--remember")
MAX_SUDO_PARENTS = 2


def _require(value):
    if not value:
        raise ValueError("Unverified cap handoff ancestry")


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _trusted_file(paths, absolute):
    """Inspect a fixed regular file below real, root-owned, nonwritable dirs."""
    location = paths.at(absolute)
    current = paths.root
    for component in (None, *location.relative_to(paths.root).parts):
        if component is not None:
            current = current / component
        info = current.lstat()
        _require(info.st_uid == 0 and not info.st_mode & 0o022 and not stat.S_ISLNK(info.st_mode))
        _require(stat.S_ISREG(info.st_mode) if current == location else stat.S_ISDIR(info.st_mode))
    return _identity(info)


def _installed_files(paths):
    # python3 is the distribution-owned version symlink. Validate the link and
    # its parent separately, then trust only a regular python3[.N] in /usr/bin.
    python = paths.at(PYTHON)
    if python.is_symlink():
        info = python.lstat()
        _require(info.st_uid == 0)
        resolved = python.resolve(strict=True)
        name = "/" + resolved.relative_to(paths.root).as_posix()
        _require(re.fullmatch(r"/usr/bin/python3(?:\.\d+)?", name) is not None)
    else:
        name = PYTHON
    values = {path: _trusted_file(paths, path)
              for path in (name, SUDO, SHELL, CLIENT, HELPER, MODULE, LAUNCHER, "/etc/passwd")}
    _require(all(values[path][2] & 0o111 for path in (name, SUDO, SHELL)))
    # The link's path shares the already checked /usr/bin directory. Retain its
    # identity so a concurrent interpreter-link replacement invalidates proof.
    values[PYTHON] = _identity(python.lstat())
    return name, values


def _pi_uid(paths):
    entries = [line.split(":") for line in paths.at("/etc/passwd").read_text().splitlines()
               if line.startswith("pi:")]
    _require(len(entries) == 1 and len(entries[0]) == 7)
    uid = int(entries[0][2])
    _require(1000 <= uid < 60000)
    return uid


def _stat_identity(process):
    before, after = (process / "stat").read_text().rsplit(") ", 1)
    _require(before.startswith(process.name + " (") and after)
    fields = after.split()
    _require(len(fields) >= 20 and fields[0] not in ("Z", "X", "x"))
    parent, start = int(fields[1]), int(fields[19])
    _require(parent > 0 and start > 0)
    return parent, start


@dataclass(frozen=True)
class _Process:
    pid: int
    parent: int
    start: int
    uids: tuple[int, ...]
    argv: tuple[str, ...]
    executable: str
    executable_identity: tuple


def _process(paths, pid):
    process = paths.at("/proc") / str(pid)
    parent, start = _stat_identity(process)
    raw = (process / "cmdline").read_bytes()
    _require(0 < len(raw) <= 4096 and raw.endswith(b"\0"))
    argv = tuple(value.decode("utf-8") for value in raw[:-1].split(b"\0"))
    _require(all(argv))
    fields = dict(line.split(":", 1) for line in (process / "status").read_text().splitlines() if ":" in line)
    uids = tuple(int(value) for value in fields["Uid"].split())
    _require(len(uids) == 4 and int(fields["PPid"]) == parent)
    executable = os.readlink(process / "exe")
    _require(executable.startswith("/") and not executable.endswith(" (deleted)"))
    identity = _identity((process / "exe").stat())
    _require(_stat_identity(process) == (parent, start))
    return _Process(pid, parent, start, uids, argv, executable, identity)


def _matches_executable(process, absolute, files):
    return process.executable == absolute and process.executable_identity == files[absolute]


def _request(argv, script, *, status=False):
    _require(argv[:4] == (PYTHON, "-I", "-B", script))
    if status and argv[4:] == ("--status",):
        return None
    if argv[4:] == ("--restore",) or script == CLIENT and argv[4:] == ("--restore", "--probe"):
        return ("--restore",)
    _require(len(argv) == 6 and argv[4] in ACTIONS and argv[5] in TARGETS)
    return argv[4:]


def _observe(paths):
    _require(os.geteuid() == 0 and Path(__file__).as_posix() == MODULE)
    helper = _process(paths, os.getpid())
    request = _request(helper.argv, HELPER, status=True)
    _require(helper.uids == (0, 0, 0, 0))
    python, files = _installed_files(paths)
    _require(_matches_executable(helper, python, files))
    pi = _pi_uid(paths)
    observed = [helper]
    process = _process(paths, helper.parent)
    sudo_argv = (SUDO, "-n", *helper.argv)
    sudo_count = 0
    while process.argv == sudo_argv:
        _require(sudo_count < MAX_SUDO_PARENTS and _matches_executable(process, SUDO, files))
        _require(process.uids in ((pi, 0, 0, 0), (0, 0, 0, 0)))
        _require(process.pid not in {row.pid for row in observed})
        observed.append(process)
        sudo_count += 1
        process = _process(paths, process.parent)
    _require(sudo_count >= 1)
    client = process
    client_request = _request(client.argv, CLIENT)
    _require(request is None or request == client_request)
    _require(client.uids == (pi, pi, pi, pi) and _matches_executable(client, python, files))
    _require(client.pid not in {row.pid for row in observed})
    observed.append(client)
    shell = _process(paths, client.parent)
    _require(shell.argv == ("sh", "-c", LAUNCHER))
    _require(shell.uids == (pi, pi, pi, pi) and _matches_executable(shell, SHELL, files))
    _require(shell.pid not in {row.pid for row in observed})
    children = (paths.at("/proc") / str(shell.pid) / "task" / str(shell.pid) / "children").read_text().split()
    _require(children == [str(client.pid)])
    observed.append(shell)
    return shell.pid, tuple(observed), tuple(sorted(files.items()))


def passive_launcher_parent(paths):
    """Return one independently verified waiting-shell PID, or no exception.

    Ordinary app/status callers, other setup tools, untrusted code, additional
    commands, unknown sudo topology, inaccessible proc data and process churn
    all retain the original conservative application-name classification.
    """
    try:
        first = _observe(paths)
        _require(_observe(paths) == first)
        return first[0]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
