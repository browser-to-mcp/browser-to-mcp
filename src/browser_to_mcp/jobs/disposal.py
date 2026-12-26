"""Recover private job directories left by a terminated managed connection."""

import fcntl
import os
import shutil
import stat
from pathlib import Path
from tempfile import gettempdir

PREFIX = "browser-to-mcp-preview-"
MARKER = ".browser-to-mcp-disposable-v1"


def lease(directory: Path):
    """Lock before writing the marker. A child inherits the lock during its phase."""
    marker = (directory / MARKER).open("xb")
    try:
        fcntl.flock(marker, fcntl.LOCK_EX | fcntl.LOCK_NB)
        marker.write(directory.name.encode("ascii"))
        marker.flush()
        return marker
    except BaseException:
        marker.close()
        raise


def recover_abandoned():
    for directory in Path(gettempdir()).glob(PREFIX + "*"):
        try:
            info = directory.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                continue
            path = directory / MARKER
            if not stat.S_ISREG(path.lstat().st_mode):
                continue
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as marker:
                fcntl.flock(marker, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if marker.read(256) == os.fsencode(directory.name) and os.path.samefile(path, fd):
                    shutil.rmtree(directory)
        except OSError:
            # Live owner, concurrent teardown or inaccessible directory.
            continue
