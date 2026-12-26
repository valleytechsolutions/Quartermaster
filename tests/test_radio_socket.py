"""Namespaced desktop helpers must survive ordinary imports and isolated workers."""

import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading

import pytest

ROOT = Path(__file__).resolve().parents[1]


def isolated(code, env):
    return subprocess.run([sys.executable, "-I", "-c",
                           "import sys; sys.path.insert(0, sys.argv[1]); " + code, str(ROOT)],
                          env=env, capture_output=True, text=True, timeout=20, check=True)


@pytest.mark.parametrize("override", [None, "", "/run/quartermaster-typix/radio.sock"])
def test_socket_defaults_follow_process_environment(override):
    env = dict(os.environ)
    env.pop("QM_RADIO_SOCKET", None)
    if override is not None:
        env["QM_RADIO_SOCKET"] = override
    result = isolated("from quartermaster.radio import helper_client as h; import json; "
                      "print(json.dumps([h.SOCKET, h.Client().path, h.connect.__defaults__[0], "
                      "h.state.__defaults__[0]]))", env)
    assert json.loads(result.stdout) == [override or "/run/quartermaster/radio.sock"] * 4


def test_isolated_worker_uses_desktop_socket(tmp_path):
    path = str(tmp_path / "r.sock")
    server = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    server.bind(path)
    server.listen(4)
    server.settimeout(15)
    commands, errors = [], []

    def answer():
        try:
            for _ in range(4):
                connection, _ = server.accept()
                with connection:
                    connection.settimeout(5)
                    request = json.loads(connection.recv(4096))
                    commands.append(request["cmd"])
                    connection.send(b"J" + json.dumps({"id": request["id"], "ok": True,
                                                       "features": ["exclusive_scan_v1"]}).encode())
        except Exception as exc:
            errors.append(exc)

    worker = threading.Thread(target=answer, daemon=True)
    worker.start()
    try:
        code = """
from quartermaster.radio import helper_client as h, managed_scan
from types import SimpleNamespace
direct = h.Client().open()
assert direct.request('hello')['features'] == ['exclusive_scan_v1']
direct.close()
client, state, detail = h.connect()
assert state == 'ready', detail
client.close()
assert h.state({'direct_scan': True})[0] == 'ready'
lease = managed_scan.Lease(None, SimpleNamespace(read=lambda: []))
assert 'exclusive_scan_v1' in lease._helper().features
lease.client.close()
"""
        isolated(code, dict(os.environ, QM_RADIO_SOCKET=path))
        worker.join(5)
        assert not worker.is_alive()
        assert errors == []
        assert commands == ["hello"] * 4
    finally:
        server.close()
