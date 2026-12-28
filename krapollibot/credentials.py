"""Read a private token file without importing executable configuration."""

import os
from pathlib import Path
import re
import stat


def load_token():
    directory = os.environ.get("CREDENTIALS_DIRECTORY")
    configured = os.environ.get("KRAPOLLI_TOKEN_FILE")
    if directory:
        path = Path(directory) / "bot_token"
    elif configured:
        path = Path(configured)
    else:
        raise RuntimeError("No bot credential configured")
    if not path.is_absolute():
        raise RuntimeError("Credential path must be absolute")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077
                    or info.st_uid not in (0, os.geteuid()) or info.st_nlink != 1):
                raise RuntimeError("Insecure credential file")
            raw = stream.read(513)
    except (OSError, ValueError):
        raise RuntimeError("Unable to read bot credential") from None
    if len(raw) > 512 or not re.fullmatch(rb"[1-9][0-9]*:[A-Za-z0-9_-]{20,}\r?\n?", raw):
        raise RuntimeError("Invalid credential format")
    return raw.rstrip(b"\r\n").decode("ascii")
