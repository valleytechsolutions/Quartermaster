"""Synthetic proc ancestry; no helper, process, device or host is controlled."""
from dataclasses import replace
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools import cap_handoff_owner as owner
from tools import scout_gpio_trial as trial


@unittest.skipUnless(os.name == "posix" and hasattr(os, "geteuid") and os.geteuid() == 0,
                     "Synthetic root-owned Linux proc/filesystem fixture")
class CapHandoffOwnerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="cap-handoff-test-")
        self.addCleanup(self.temporary.cleanup)
        self.paths = trial.HostPaths(Path(self.temporary.name) / "host")
        self.paths.root.mkdir(mode=0o755)
        self.rows = {}
        self.python = "/usr/bin/python3.13"
        for name in (self.python, owner.SUDO, owner.SHELL, owner.CLIENT, owner.HELPER,
                     owner.MODULE, owner.LAUNCHER):
            self.put(name, b"root-owned installed fixture\n", 0o755 if name.startswith("/usr/bin/") else 0o644)
        self.paths.at(owner.PYTHON).symlink_to("python3.13")
        self.put("/etc/passwd", b"root:x:0:0:root:/root:/bin/sh\npi:x:1000:1000::/home/pi:/bin/sh\n")
        self.make_chain()
        original_readlink = os.readlink

        def readlink(path, *args, **kwargs):
            value = original_readlink(path, *args, **kwargs)
            path = Path(path)
            if path.name == "exe" and path.parent.parent == self.paths.at("/proc"):
                # The fixture symlink points inside its fake root for stat(),
                # while a real /proc/PID/exe reports the installed absolute path.
                return "/" + Path(value).relative_to(self.paths.root).as_posix()
            return value

        for patcher in (patch.object(owner, "__file__", owner.MODULE),
                        patch.object(owner.os, "getpid", return_value=445),
                        patch.object(owner.os, "readlink", side_effect=readlink)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def put(self, name, data, mode=0o644):
        path = self.paths.at(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        for directory in (path.parent, *path.parent.parents):
            if directory == self.paths.root or self.paths.root in directory.parents:
                directory.chmod(0o755)
        path.write_bytes(data)
        path.chmod(mode)
        return path

    def process(self, pid, parent, argv, executable, uids=(1000, 1000, 1000, 1000), start=None):
        start = start if start is not None else pid * 10
        row = dict(parent=parent, argv=list(argv), executable=executable, uids=uids, start=start)
        self.rows[pid] = row
        fields = ["S", str(parent), *(["0"] * 17), str(start), "0", "0"]
        self.put(f"/proc/{pid}/stat", (str(pid) + " (fixture) " + " ".join(fields) + "\n").encode())
        self.put(f"/proc/{pid}/cmdline", b"\0".join(value.encode() for value in argv) + b"\0")
        self.put(f"/proc/{pid}/status", (f"PPid:\t{parent}\nUid:\t" + "\t".join(map(str, uids)) + "\n").encode())
        self.put(f"/proc/{pid}/maps", b"")
        self.put(f"/proc/{pid}/task/{pid}/children", b"")
        self.paths.at(f"/proc/{pid}/fd").mkdir(exist_ok=True)
        link = self.paths.at(f"/proc/{pid}/exe")
        if link.is_symlink():
            link.unlink()
        link.symlink_to(self.paths.at(executable))

    def change(self, pid, **changes):
        row = dict(self.rows[pid], **changes)
        self.process(pid, **row)

    def make_chain(self, action="--select", target="lora", helper_status=False, monitor=False, probe=False):
        helper_argv = [owner.PYTHON, "-I", "-B", owner.HELPER]
        request = [action] if action == '--restore' else [action, target]
        helper_argv += ["--status"] if helper_status else request
        client_argv = [owner.PYTHON, "-I", "-B", owner.CLIENT, *request, *(['--probe'] if probe else [])]
        self.process(442, 440, ["sh", "-c", owner.LAUNCHER], owner.SHELL)
        self.process(443, 442, client_argv, self.python)
        sudo_argv = [owner.SUDO, "-n", *helper_argv]
        self.process(444, 443, sudo_argv, owner.SUDO, (1000, 0, 0, 0))
        if monitor:
            self.process(446, 444, sudo_argv, owner.SUDO, (0, 0, 0, 0))
        self.process(445, 446 if monitor else 444, helper_argv, self.python, (0, 0, 0, 0))
        self.put("/proc/442/task/442/children", b"443\n")

    def assert_blocked(self, pid="442"):
        self.assertIsNone(owner.passive_launcher_parent(self.paths))
        with self.assertRaisesRegex(trial.TrialError, pid):
            trial.check_idle(self.paths)

    def test_exact_installed_select_and_activate_chains_pass_name_check(self):
        for action in owner.ACTIONS:
            for target in owner.TARGETS:
                with self.subTest(action=action, target=target):
                    self.make_chain(action, target)
                    self.assertEqual(owner.passive_launcher_parent(self.paths), 442)
                    trial.check_idle(self.paths)

    def test_expected_sudo_monitor_and_real_pi_uid_are_supported(self):
        self.make_chain(monitor=True)
        self.assertEqual(owner.passive_launcher_parent(self.paths), 442)
        trial.check_idle(self.paths)

    def test_detached_owner_session_keeps_exact_parent_ancestry(self):
        for monitor in (False, True):
            self.make_chain('--remember', 'scout', monitor=monitor)
            # setsid changes process-group/session identities, not PPid. sudo
            # may keep its monitor; all ordinary ancestry and FD checks remain.
            for pid in ((444, 445, 446) if monitor else (444, 445)):
                path = self.paths.at(f'/proc/{pid}/stat')
                prefix, tail = path.read_text().rsplit(') ', 1)
                fields = tail.split()
                fields[2:4] = ['444', '444']
                path.write_text(prefix + ') ' + ' '.join(fields) + '\n')
            self.assertEqual(owner.passive_launcher_parent(self.paths), 442)
            trial.check_idle(self.paths)

    def test_restore_has_no_target_and_only_client_can_preserve_probe(self):
        for probe in (False, True):
            self.make_chain('--restore', probe=probe)
            self.assertEqual(owner.passive_launcher_parent(self.paths), 442)
            trial.check_idle(self.paths)
        self.change(445, argv=[owner.PYTHON, '-I', '-B', owner.HELPER, '--restore', '--probe'])
        self.assert_blocked()

    def test_status_only_within_fixed_handoff_can_recognize_parent(self):
        self.make_chain("--activate", "scout", helper_status=True)
        self.assertEqual(owner.passive_launcher_parent(self.paths), 442)
        trial.check_idle(self.paths)
        self.change(443, argv=["python3", "-m", "quartermaster"])
        self.assert_blocked()

    def test_other_real_application_and_capture_processes_still_block(self):
        for argv, executable in ((["python3", "-m", "quartermaster"], self.python),
                                 (["/usr/bin/tcpdump"], owner.SUDO)):
            with self.subTest(argv=argv):
                self.process(777, 440, argv, executable)
                self.assertEqual(owner.passive_launcher_parent(self.paths), 442)
                with self.assertRaisesRegex(trial.TrialError, "777"):
                    trial.check_idle(self.paths)

    def test_matching_unrelated_wrapper_is_never_exempt(self):
        self.process(778, 440, ["sh", "-c", owner.LAUNCHER], owner.SHELL)
        with self.assertRaisesRegex(trial.TrialError, "778"):
            trial.check_idle(self.paths)

    def test_shell_device_descriptors_and_gpio_mappings_still_block(self):
        from tools import cap_profile_plan as planner
        descriptor = self.paths.at("/proc/442/fd/9")
        descriptor.symlink_to("/dev/ttyACM0")
        with self.assertRaisesRegex(trial.TrialError, "device is in use"):
            planner._active_users(self.paths)
        descriptor.unlink()
        self.put("/proc/442/maps", b"0000-1000 rw-s 0000 00:00 0 /dev/gpiomem0\n")
        with self.assertRaisesRegex(trial.TrialError, "GPIO memory is mapped"):
            planner._active_users(self.paths)

    def test_extra_shell_command_and_lookalike_executable_get_no_exception(self):
        self.change(442, argv=["sh", "-c", owner.LAUNCHER + "; something-else"])
        self.assertIsNone(owner.passive_launcher_parent(self.paths))
        self.make_chain()
        self.change(442, executable=owner.SUDO)
        self.assert_blocked()

    def test_unexpected_argv_and_action_combinations_fail_closed(self):
        alternatives = (
            (443, [owner.PYTHON, "-B", owner.CLIENT, "--select", "lora"]),
            (443, [owner.PYTHON, "-I", "-B", owner.CLIENT, "--activate", "lora"]),
            (443, [owner.PYTHON, "-I", "-B", owner.CLIENT, "--select", "scout"]),
            (443, [owner.PYTHON, "-I", "-B", "/tmp/cap_profile_client.py", "--select", "lora"]),
            (444, [owner.SUDO, "-n", "/bin/sh", "-c", "something-else"]),
            (445, [owner.PYTHON, "-I", "-B", owner.HELPER, "--select", "lora", "--extra"]),
        )
        for pid, argv in alternatives:
            with self.subTest(pid=pid, argv=argv):
                self.make_chain()
                self.change(pid, argv=argv)
                self.assert_blocked()

    def test_altered_ancestry_and_extra_shell_child_fail_closed(self):
        for pid, parent in ((445, 443), (444, 442), (443, 440)):
            with self.subTest(pid=pid):
                self.make_chain()
                self.change(pid, parent=parent)
                self.assert_blocked()
        self.make_chain()
        self.put("/proc/442/task/442/children", b"443 779\n")
        self.assert_blocked()

    def test_each_wrong_uid_or_executable_fails_closed(self):
        for pid in (442, 443, 444, 445):
            with self.subTest(pid=pid, wrong="uid"):
                self.make_chain()
                self.change(pid, uids=(1001, 1001, 1001, 1001))
                self.assert_blocked()
            with self.subTest(pid=pid, wrong="exe"):
                self.make_chain()
                self.change(pid, executable=owner.SUDO if pid != 444 else self.python)
                self.assert_blocked()

    def test_process_start_time_change_between_snapshots_fails_closed(self):
        original = owner._process
        count = 0

        def changed(paths, pid):
            nonlocal count
            value = original(paths, pid)
            if pid == 443:
                count += 1
                if count % 2 == 0:
                    value = replace(value, start=value.start + 1)
            return value

        with patch.object(owner, "_process", side_effect=changed):
            self.assert_blocked()

    def test_process_identity_change_during_one_read_fails_closed(self):
        original = owner._stat_identity
        counts = {}

        def changed(process):
            value = original(process)
            counts[process.name] = counts.get(process.name, 0) + 1
            return (value[0], value[1] + 1) if process.name == "443" and counts[process.name] % 2 == 0 else value

        with patch.object(owner, "_stat_identity", side_effect=changed):
            self.assert_blocked()

    def test_untrusted_installed_files_symlink_or_parent_fail_closed(self):
        for name in (owner.CLIENT, owner.HELPER, owner.MODULE, owner.LAUNCHER):
            with self.subTest(name=name):
                path = self.paths.at(name)
                path.chmod(0o666)
                self.assert_blocked()
                path.chmod(0o644)
        directory = self.paths.at(owner.APP)
        directory.chmod(0o777)
        self.assert_blocked()
        directory.chmod(0o755)
        launcher = self.paths.at(owner.LAUNCHER)
        launcher.unlink()
        launcher.symlink_to(self.paths.at(owner.CLIENT))
        self.assert_blocked()

    def test_source_checkout_missing_proc_and_permission_errors_grant_nothing(self):
        with patch.object(owner, "__file__", "/tmp/cap_handoff_owner.py"):
            self.assert_blocked()
        with patch.object(owner, "_process", side_effect=PermissionError("cannot inspect")):
            self.assert_blocked()
        self.paths.at("/proc/444/stat").unlink()
        self.assert_blocked()

    def test_other_setup_helpers_and_external_status_get_no_exception(self):
        self.change(445, argv=[owner.PYTHON, "-I", "-B", owner.APP + "/tools/scout_gpio_setup.py", "--disable"])
        self.assert_blocked()
        self.make_chain(helper_status=True)
        self.change(443, argv=[owner.PYTHON, "-c", "read_only_check"])
        self.assert_blocked()

    def test_environment_cannot_supply_exempt_pid_or_paths(self):
        self.change(443, argv=["python3", "-m", "quartermaster"])
        with patch.dict(os.environ, {"QUARTERMASTER_CAP_PARENT": "442", "SUDO_PID": "442",
                                    "PYTHONPATH": owner.APP, "GH0ST_SHELL_FD": "9"}):
            self.assert_blocked()


if __name__ == "__main__":
    unittest.main()
