"""Private, page-scoped approvals. No lookup in workflow or working directories."""

import os
import stat
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from .profiles import decode

MAX_BYTES = 65536


def read(path):
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("Expected a regular file.")
    with path.open("rb") as file:
        data = file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("Profile is too large.")
    return data


def _private(path, kind):
    info = path.lstat()
    if not kind(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("Unsafe profile storage.")


def _path(page, *, create=False):
    root = Path(os.environ.get("BROWSER_TO_MCP_HOME") or Path.home() / ".browser-to-mcp")
    if not root.is_absolute():
        raise ValueError("Expected an absolute runtime home.")
    directory = root / "listing-profiles"
    if create:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not create and not directory.exists():
        raise FileNotFoundError
    _private(root, stat.S_ISDIR)
    if create:
        directory.mkdir(mode=0o700, exist_ok=True)
    _private(directory, stat.S_ISDIR)
    return directory / (sha256(page.encode()).hexdigest() + ".approval")


def local(page):
    try:
        path = _path(page)
        _private(path, stat.S_ISREG)
        key, data = read(path).split(b"\n", 1)
        rule = decode(data)
        if rule.page != page or rule.key.encode() != key:
            raise ValueError("Profile changed.")
        return rule
    except FileNotFoundError:
        return None
    except (OSError, TypeError, ValueError, RecursionError, OverflowError):
        raise ValueError("Cannot verify the local profile.") from None


def approve(data, key):
    rule = decode(data)
    payload = rule.key.encode() + b"\n" + data
    if key != rule.key or len(payload) > MAX_BYTES:
        raise ValueError("Review the profile again.")
    path = _path(rule.page, create=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        try:
            file.write(payload)
            file.flush()
            os.replace(file.name, path)
        finally:
            Path(file.name).unlink(missing_ok=True)


def remove(page, key):
    rule = local(page)
    if not rule or key != rule.key:
        raise ValueError("No matching approval.")
    _path(page).unlink()
