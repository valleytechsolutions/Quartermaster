"""A scan request that times out is shown as a sentence, not as the command that was run."""

import subprocess

from quartermaster.radio import wifi


def test_timed_out_request_reads_plainly_and_clears_after_the_next_scan():
    said, tries = [], []

    class Scanner(wifi.AdapterScanner):
        def scan(self):
            tries.append(1)
            if len(tries) == 1:
                raise subprocess.TimeoutExpired(["nmcli", "device", "wifi", "rescan", "ifname", "wlan0"], 10)
            return []

    class Gone:
        def __init__(self):
            self.done = False

        def is_set(self):
            return self.done

        def wait(self, _):
            said.append(scanner.last_error)
            self.done = len(said) == 2

    scanner = Scanner({"interface": "wlan0", "bands": ["2.4"]})
    pool = wifi.WifiFleet([], lambda *_: None)
    pool._loop(scanner, Gone())
    assert said == ["Wi-Fi scan timed out. Trying again.", ""]
