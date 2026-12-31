"""Restart the installed app with its update result after all app owners close."""
import argparse
import json
import os
from pathlib import Path
import sys

ROOTS = (Path('/usr/share/APPLaunch/apps/quartermaster'), Path('/usr/lib/quartermaster/app'))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version', required=True)
    parser.add_argument('--display', required=True, choices=('cardputer', 'st7735-128', 'st7789-240'))
    parser.add_argument('--pi-aio-config')
    args = parser.parse_args(argv)
    root = next((p for p in ROOTS if Path(__file__).absolute() == p / 'tools/update_client.py'), None)
    if root is None:
        return 2
    sys.path.insert(0, str(root))
    from quartermaster.system import update_client as client
    platform = client.installed_platform()
    if platform is None or client.ROOTS[platform] != root:
        return 2
    restart = client.restart_arguments(args.display, args.pi_aio_config, platform=platform)
    result = client.invoke(platform, args.version)
    if not result['restart_safe']:
        print(result['reason'], file=sys.stderr)
        # The DIY service uses Restart=on-failure. This deliberate stop must
        # not cause that service to reopen an unverified partial installation.
        return 0
    os.environ[client.NOTICE] = json.dumps(result)
    os.chdir(root)
    with client.across_exec():
        os.execv(client.PYTHON, [client.PYTHON, '-B', '-m', 'quartermaster', *restart])
    return 2


if __name__ == '__main__':
    raise SystemExit(main())
