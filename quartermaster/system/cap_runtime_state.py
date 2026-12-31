"""Passive validation of the current boot's owned cap runtime handover.

This module never writes, opens a device, runs a helper or infers cap presence.
An absent marker preserves the existing boot-profile rules. A present marker
that cannot be verified blocks both cap transports until its owner resolves it.
"""
import json
import os
from pathlib import Path
import stat

TOOL = 'quartermaster-cap-runtime-v1'
DIRECTORY = '/run/quartermaster/cap-runtime'
MARKER = DIRECTORY + '/status.json'
OVERLAY_NAME = 'quartermaster-cap-lora'
OVERLAYS = '/sys/kernel/config/device-tree/overlays'
OVERLAY_SHA256 = 'd46beeeb7ca41f0abfe384320efe13bf409f43343ed3e3a0560e33659b71308a'
SPI = '/soc/spi@7e204000'
GPIO = '/soc/gpio@7e200000'
FIELDS = {'schema', 'tool', 'boot_id', 'runtime_profile', 'runtime_pending',
          'target_profile', 'overlay_sha256', 'hardware_verified'}
REASON = 'Runtime cap ownership is not verified. Close cap connections and check Switch cap.'
ATTRIBUTE_LIMITS = {'path': 4096, 'dtbo': 4096, 'status': 128}


def _configfs_mount(root):
    mountpoint = '/sys/kernel/config'
    rows = [tuple(line.split()) for line in _at(root, '/proc/mounts').read_text().splitlines()]
    mounted = [row for row in rows if len(row) >= 4 and
               (row[1] == mountpoint or row[1].startswith(mountpoint + '/'))]
    _require(len(mounted) == 1 and mounted[0][1] == mountpoint and mounted[0][2] == 'configfs'
             and 'rw' in mounted[0][3].split(','))
    return mounted[0]


def configfs_attribute(root, name, owner=0):
    """Read one fixed owned attribute, validating its inode only while open.

    Configfs materializes attribute inodes on lookup and does not promise their
    identity after close. Keep the directory and attribute descriptors held
    through every identity check; ordinary disk files retain their own reader.
    """
    _require(name in ATTRIBUTE_LIMITS)
    root = Path(root).absolute()
    mounted = _configfs_mount(root)
    parent = _at(root, OVERLAYS + '/' + OVERLAY_NAME)
    _trusted(root, parent, owner, directory=True)
    _require({p.name for p in parent.parent.iterdir()} == {OVERLAY_NAME})
    _require({p.name for p in parent.iterdir()} == set(ATTRIBUTE_LIMITS))
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_CLOEXEC', 0)
    folder = os.open(parent, flags | os.O_DIRECTORY)
    try:
        directory_identity = lambda value: (value.st_dev, value.st_ino, value.st_mode, value.st_uid, value.st_gid)
        directory_before = os.fstat(folder)
        _require(directory_identity(directory_before) == directory_identity(parent.lstat()))
        descriptor = os.open(name, flags, dir_fd=folder)
        try:
            before = os.fstat(descriptor)
            _require(stat.S_ISREG(before.st_mode) and before.st_uid == owner and before.st_nlink == 1
                     and stat.S_IMODE(before.st_mode) == (0o444 if name == 'status' else 0o644))
            data = bytearray()
            limit = ATTRIBUTE_LIMITS[name]
            while len(data) <= limit:
                chunk = os.read(descriptor, limit + 1 - len(data))
                if not chunk:
                    break
                data.extend(chunk)
            _require(len(data) <= limit)
            identity = lambda value: (value.st_dev, value.st_ino, value.st_mode, value.st_uid, value.st_gid,
                                      value.st_nlink, value.st_size, value.st_mtime_ns, value.st_ctime_ns)
            # No attribute path stat is compared before open or after close.
            _require(identity(before) == identity(os.fstat(descriptor)) ==
                     identity(os.stat(name, dir_fd=folder, follow_symlinks=False)))
            _trusted(root, parent, owner, directory=True)
            _require(directory_identity(directory_before) == directory_identity(os.fstat(folder)) ==
                     directory_identity(parent.lstat()))
            _require({p.name for p in parent.parent.iterdir()} == {OVERLAY_NAME})
            _require({p.name for p in parent.iterdir()} == set(ATTRIBUTE_LIMITS))
            _require(_configfs_mount(root) == mounted)
            return bytes(data)
        finally:
            os.close(descriptor)
    finally:
        os.close(folder)


def _at(root, name):
    return root / name.lstrip('/')


def _require(condition):
    if not condition:
        raise ValueError(REASON)


def _trusted(root, path, owner, *, mode=None, directory=False):
    _require(path.is_relative_to(root) and '..' not in path.parts)
    for entry in (path, *path.parents):
        info = entry.lstat()
        _require(info.st_uid == owner and not info.st_mode & 0o022 and not stat.S_ISLNK(info.st_mode))
        _require(stat.S_ISDIR(info.st_mode) if entry != path or directory else
                 stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
        if entry == path and mode is not None:
            _require(stat.S_IMODE(info.st_mode) == mode)
        if entry == root:
            return
    raise ValueError(REASON)


def _read_marker(root, owner):
    path = _at(root, MARKER)
    _trusted(root, path, owner, mode=0o644)
    before = path.stat()
    _require(before.st_size <= 4096)
    with os.fdopen(os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)), 'rb') as stream:
        raw = stream.read(4097)
        after = os.fstat(stream.fileno())
    identity = lambda value: (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns)
    _require(len(raw) <= 4096 and identity(before) == identity(after) == identity(path.stat()))
    def unique(pairs):
        result = {}
        for key, value in pairs:
            _require(key not in result)
            result[key] = value
        return result
    value = json.loads(raw, object_pairs_hook=unique)
    _require(type(value) is dict and set(value) == FIELDS)
    _require(type(value['schema']) is int and value['schema'] == 1 and value['tool'] == TOOL)
    _require(type(value['runtime_pending']) is bool and value['hardware_verified'] is False)
    _require(value['runtime_profile'] in ('scout', 'lora', None) and value['target_profile'] in ('scout', 'lora'))
    _require(value['runtime_profile'] is None if value['runtime_pending'] else
             value['runtime_profile'] == value['target_profile'])
    _require(value['overlay_sha256'] == OVERLAY_SHA256)
    _require(value['boot_id'] == _at(root, '/proc/sys/kernel/random/boot_id').read_text().strip())
    return value


def _enabled(path):
    _require(path.is_dir())
    item = path / 'status'
    return not item.exists() or item.read_bytes().rstrip(b'\0') in (b'ok', b'okay')


def _driver(root, name, driver, node):
    device = _at(root, '/sys/bus/spi/devices/' + name)
    link = device / 'driver'
    _require(link.is_symlink() and link.resolve(strict=True) == _at(root, '/sys/bus/spi/drivers/' + driver))
    link = device / 'of_node'
    _require(link.is_symlink() and link.resolve(strict=True) == _at(root, '/sys/firmware/devicetree/base' + node))


def _character_device(path):
    return stat.S_ISCHR(path.stat().st_mode)


def live_profile(root=Path('/')):
    """Exact Scout-based runtime shape, independent of the public marker."""
    root = Path(root).absolute()
    dt = _at(root, '/proc/device-tree')
    spi, gpio = dt / SPI.lstrip('/'), dt / GPIO.lstrip('/')
    _require(_enabled(spi) and b'brcm,bcm2835-spi' in (spi / 'compatible').read_bytes().split(b'\0'))
    _require((gpio / 'spi0_cs_pins/brcm,pins').read_bytes() == (8).to_bytes(4, 'big'))
    phandle = (gpio / 'phandle').read_bytes()
    _require(len(phandle) == 4 and (spi / 'cs-gpios').read_bytes() == phandle + (8).to_bytes(4, 'big') + (1).to_bytes(4, 'big'))
    # The owned child overlay resolves &gpio before registering spidev@1.
    # Validate that fixup before any activation can request a GPIO line.
    _require((dt / '__symbols__/gpio').read_bytes() == (GPIO + '\0').encode('ascii'))
    _require((gpio / '#gpio-cells').read_bytes() == (2).to_bytes(4, 'big'))
    _require((gpio / 'gpio-controller').read_bytes() == b'')
    display = spi / 'st7789v@0'
    _require(_enabled(display) and (display / 'reg').read_bytes() == bytes(4))
    _require(b'cardputerzero,st7789v_lcd' in (display / 'compatible').read_bytes().split(b'\0'))
    _driver(root, 'spi0.0', 'panel-mipi-dbi-spi', SPI + '/st7789v@0')
    _require(not _enabled(dt / 'gpio-spi-cs'))
    secondary = spi / 'spidev@1'
    _require((secondary / 'reg').read_bytes() == (1).to_bytes(4, 'big'))
    _require((secondary / 'compatible').read_bytes().split(b'\0')[0] == b'spidev')
    _require(not any(path.is_dir() for path in secondary.iterdir()))
    _require(not os.path.lexists(secondary / 'spi-cs-high') and not os.path.lexists(secondary / 'cs-gpio'))
    device = _at(root, '/dev/spidev0.1')
    binding = _at(root, '/sys/bus/spi/devices/spi0.1')
    if not _enabled(secondary):
        _require(not os.path.lexists(secondary / 'cs-gpios'))
        _require(not os.path.lexists(device) and not os.path.lexists(binding))
        return 'scout'
    _require((secondary / 'cs-gpios').read_bytes() == phandle + (7).to_bytes(4, 'big') + (1).to_bytes(4, 'big'))
    _driver(root, 'spi0.1', 'spidev', SPI + '/spidev@1')
    _require(_character_device(device))
    return 'lora'


def status(root=Path('/'), owner=0):
    """None when absent; verified current-boot profile or a blocking record."""
    root = Path(root).absolute()
    try:
        # ENOENT alone means no runtime owner. Inaccessible, redirected or
        # untrusted parents must not fall back to boot-profile permissions.
        for name in ('/run', '/run/quartermaster', DIRECTORY):
            path = _at(root, name)
            try:
                path.lstat()
            except FileNotFoundError:
                return None
            _trusted(root, path, owner, directory=True,
                     mode=0o755 if name != '/run' else None)
        present = {}
        for name in ('status.json', 'receipt.json'):
            try:
                _at(root, DIRECTORY + '/' + name).lstat()
                present[name] = True
            except FileNotFoundError:
                present[name] = False
        if not any(present.values()):
            return None
        _require(all(present.values()))
        # The app can inspect the private owner's metadata without reading it.
        _trusted(root, _at(root, DIRECTORY + '/receipt.json'), owner, mode=0o600)
        value = _read_marker(root, owner)
        if value['runtime_pending']:
            return dict(value, blocked=True, reason='Runtime cap handover is unfinished. Check Switch cap before connecting.')
        _require(value['runtime_profile'] in ('scout', 'lora'))
        _require(live_profile(root) == value['runtime_profile'])
        overlay = _at(root, OVERLAYS + '/' + OVERLAY_NAME)
        if value['runtime_profile'] == 'lora':
            _require(overlay.is_dir() and configfs_attribute(root, 'status', owner).strip() == b'applied')
            _require(not configfs_attribute(root, 'path', owner).strip())
            import hashlib
            _require(hashlib.sha256(configfs_attribute(root, 'dtbo', owner)).hexdigest() == OVERLAY_SHA256)
        else:
            _require(not os.path.lexists(overlay))
        return dict(value, blocked=False, reason='Runtime host profile verified; check the fitted cap separately.')
    except (OSError, ValueError, TypeError, KeyError):
        return dict(blocked=True, runtime_profile=None, runtime_pending=True, reason=REASON)
