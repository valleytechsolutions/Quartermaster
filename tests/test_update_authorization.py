"""The DIY account's package-owned updater permission stays a fixed command."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest

POLICY = Path(__file__).parents[1] / 'packaging/quartermaster-updates.sudoers'


def arguments():
    rules = [line for line in POLICY.read_text().splitlines() if line and not line.startswith('#')]
    assert len(rules) == 1
    prefix = '_quartermaster, %quartermaster-radio ALL=(root) NOPASSWD: /usr/bin/python3 '
    assert rules[0].startswith(prefix)
    return rules[0][len(prefix):]


def test_diy_permission_is_only_fixed_python_helper_and_pi_version_arguments():
    pattern = arguments()
    assert pattern.startswith('^') and pattern.endswith('$')
    assert re.fullmatch(pattern, '-I -B /usr/lib/quartermaster/update_install.py --platform pi --version 1.5.18')


@pytest.mark.parametrize('args', [
    '-I -B /usr/lib/quartermaster/update_install.py --platform cardputer --version 1.5.18',
    '-I -B /usr/lib/quartermaster/update_install.py --platform pi --version 1.5.18~rc1',
    '-I -B /usr/lib/quartermaster/update_install.py --platform pi --version 1.5.18 --platform cardputer',
    '-I -B /usr/lib/quartermaster/update_install.py --platform pi --version 1.5.18 --help',
    '-I -B /tmp/update_install.py --platform pi --version 1.5.18',
    '-I -B /usr/lib/quartermaster/update_install.py --platform pi --version https://example.invalid',
    '-c print(1)',
])
def test_other_commands_targets_or_extra_arguments_do_not_match(args):
    assert re.fullmatch(arguments(), args) is None


@pytest.mark.skipif(not Path('/usr/sbin/visudo').is_file(), reason='visudo is required to validate the packaged policy')
def test_visudo_and_policy_parser_accept_exact_account_command_and_no_extra_privilege():
    checked = subprocess.run(['/usr/sbin/visudo', '-cf', str(POLICY)], capture_output=True, text=True)
    assert checked.returncode == 0, checked.stdout + checked.stderr
    converted = subprocess.check_output(['/usr/bin/cvtsudoers', '-f', 'json', str(POLICY)])
    value = json.loads(converted)
    assert set(value) == {'User_Specs'} and len(value['User_Specs']) == 1
    rule = value['User_Specs'][0]
    assert rule['User_List'] == [{'username': '_quartermaster'}, {'usergroup': 'quartermaster-radio'}]
    assert rule['Host_List'] == [{'hostname': 'ALL'}]
    assert rule['Cmnd_Specs'] == [dict(runasusers=[{'username': 'root'}], Options=[{'authenticate': False}],
        Commands=[{'command': '/usr/bin/python3 ' + arguments()}])]


@pytest.mark.skipif(sys.platform != 'linux' or not shutil.which('dpkg-deb'), reason='isolated Debian package fixture')
@pytest.mark.parametrize('modified', [False, True])
def test_package_upgrade_keeps_admin_policy_edits_without_touching_system_policy(tmp_path, modified):
    root = tmp_path / 'root'
    (root / 'var/lib/dpkg').mkdir(parents=True)
    (root / 'var/lib/dpkg/status').write_text('')
    (root / 'var/log').mkdir()
    original = POLICY.read_bytes()
    for index, version in enumerate(('1.0.0', '1.1.0')):
        stage = tmp_path / ('package-' + version)
        (stage / 'DEBIAN').mkdir(parents=True)
        (stage / 'DEBIAN/control').write_text('Package: qm-update-policy-fixture\nVersion: ' + version + '\n'
            'Architecture: all\nMaintainer: Test <test@example.invalid>\nDescription: isolated policy fixture\n')
        (stage / 'DEBIAN/conffiles').write_text('/etc/sudoers.d/quartermaster-updates\n')
        policy = stage / 'etc/sudoers.d/quartermaster-updates'
        policy.parent.mkdir(parents=True)
        data = original if index == 0 else original + b'# Updated package comment.\n'
        policy.write_bytes(data)
        # Non-root dpkg needs an owner-writable fixture to populate it. The
        # actual package's required 0440 mode is checked from its tar metadata.
        policy.chmod(0o640)
        package = tmp_path / (version + '.deb')
        subprocess.run(['/usr/bin/dpkg-deb', '--root-owner-group', '--build', str(stage), str(package)],
                       check=True, capture_output=True)
        run = subprocess.run(['/usr/bin/dpkg', '--root=' + str(root), '--log=' + str(root / 'var/log/dpkg.log'),
            '--force-not-root', '--force-confold', '--install', str(package)], capture_output=True,
            env=dict(os.environ, PATH='/usr/sbin:/usr/bin:/sbin:/bin'))
        assert run.returncode == 0, run.stdout + run.stderr
        installed = root / 'etc/sudoers.d/quartermaster-updates'
        if index == 0 and modified:
            installed.chmod(0o640)
            installed.write_bytes(original + b'# Existing administrator comment.\n')
            installed.chmod(0o640)
    expected = original + (b'# Existing administrator comment.\n' if modified else b'# Updated package comment.\n')
    assert installed.read_bytes() == expected
    assert installed.stat().st_mode & 0o777 == 0o640
