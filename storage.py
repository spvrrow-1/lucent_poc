# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Luca Knaak
"""JSON files the app writes itself: extraction cache, report, review decisions.

Without LUCENT_DATA_KEY they are plain JSON, as before. With a key they are
stored as Fernet tokens (AES-128-CBC plus HMAC-SHA256, from the cryptography
package). Reading a plain file while a key is set still works, so existing data
keeps loading and gets encrypted on its next write. Reading an encrypted file
without the key, or with a different key, raises StorageError instead of
silently starting from an empty state.

Writes go to a temporary file first and are then renamed, so a crash never
leaves half a file behind. New files are created readable by the owner only
(on systems that support POSIX permissions).
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

import config

# Every Fernet token starts with version byte 0x80, which is "gAAAAA" in base64.
_FERNET_PREFIX = b"gAAAAA"


class StorageError(RuntimeError):
    """Stored data exists but cannot be read with the current settings."""


def _fernet(key: str | None = None):
    key = config.DATA_KEY if key is None else key
    if not key:
        return None
    from cryptography.fernet import Fernet
    try:
        return Fernet(key.encode("ascii") if isinstance(key, str) else key)
    except (ValueError, TypeError, UnicodeEncodeError) as e:
        raise StorageError("LUCENT_DATA_KEY is not a valid Fernet key "
                           "(32 url-safe base64-encoded bytes).") from e


def check_key(key: str | None = None) -> None:
    """Raise StorageError early if a key is set but unusable."""
    _fernet(key)


def encryption_enabled() -> bool:
    return bool(config.DATA_KEY)


def is_encrypted(raw: bytes) -> bool:
    return raw.lstrip().startswith(_FERNET_PREFIX)


def encode(obj, key: str | None = None) -> bytes:
    data = json.dumps(obj, indent=2, ensure_ascii=False).encode("utf-8")
    f = _fernet(key)
    return f.encrypt(data) if f else data


def decode(raw: bytes, key: str | None = None):
    if is_encrypted(raw):
        f = _fernet(key)
        if f is None:
            raise StorageError("This file is encrypted. Set LUCENT_DATA_KEY to read it.")
        from cryptography.fernet import InvalidToken
        try:
            raw = f.decrypt(raw.strip())
        except InvalidToken as e:
            raise StorageError("This file cannot be decrypted with the current "
                               "LUCENT_DATA_KEY.") from e
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as e:
        raise StorageError("Stored file is not valid JSON.") from e


def write_json(path, obj, key: str | None = None) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = encode(obj, key)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def read_json(path, default=None, key: str | None = None):
    """Parsed JSON from path, or default if the file does not exist."""
    path = Path(path)
    if not path.is_file():
        return default
    return decode(path.read_bytes(), key)
