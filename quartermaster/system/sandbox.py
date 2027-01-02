"""Tell a record that was never written from one an app sandbox keeps from being verified.

Gh0st OS starts each app in a user namespace that maps one account: the app's
own. Linux then reports the owner of every other file, root's included, as the
overflow ID. An ownership check that expects 0 rejects even "/" there, so a
missing record looks like a damaged one.

The overflow ID never proves that root owns a file. It is used here only to
confirm that nothing is there; whatever exists stays unverified.
"""
import os
from pathlib import Path
import stat

UID_MAP = Path('/proc/self/uid_map')
OVERFLOW = Path('/proc/sys/kernel/overflowuid')


def hidden_owner(*, uid_map=UID_MAP, overflow=OVERFLOW, uid=None):
    """The ID shown for every other account when only this one is mapped, else 0.

    Any other map, unreadable or unusual, is 0: the ordinary ownership checks
    then apply unchanged.
    """
    try:
        uid = os.getuid() if uid is None else uid
        rows = [tuple(int(part) for part in line.split()) for line in Path(uid_map).read_text().splitlines()]
        hidden = int(Path(overflow).read_text())
    except (AttributeError, OSError, ValueError):
        return 0
    alone = len(rows) == 1 and len(rows[0]) == 3 and rows[0][0] == uid and rows[0][2] == 1
    return hidden if alone and uid > 0 and hidden not in (0, uid) else 0


def absent(name, owner, *, root=Path('/')):
    """True only when a name is missing below real folders this account could not have changed.

    An unreadable, redirected, writable or own-account folder proves nothing,
    and an existing name is never absent, whoever owns it.
    """
    path = Path(root)
    for part in (None, *Path(name.lstrip('/')).parts):
        path = path if part is None else path / part
        try:
            info = path.lstat()
        except FileNotFoundError:
            return part is not None
        except OSError:
            return False
        if info.st_uid != owner or info.st_mode & 0o022 or not stat.S_ISDIR(info.st_mode):
            return False
    return False
