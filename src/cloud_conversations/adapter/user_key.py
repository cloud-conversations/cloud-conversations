"""A user's public keys, and the keypair name for each."""

from __future__ import annotations

import base64
import binascii
import re
import secrets
import string

import paramiko

import cloud_conversations.db.store as store
from cloud_conversations.config import RESOURCE_PREFIX

# A key's name in cloud conversations.
_NAME = re.compile(r"[A-Za-z0-9_-]{1,32}")

_SUFFIX_CHARS = string.ascii_lowercase + string.digits
_SUFFIX_LENGTH = 6

# A public key in a chat message: its type, its data, and the rest of its line.
_PASTED = re.compile(r"\b((?:ssh|ecdsa|sk)-[\w@.-]+)[ \t]+(AAAA[A-Za-z0-9+/=]*)([^\n]*)")


def import_key(owner_id: str, name: str, public_key: str) -> store.UserKey:
    """Store an OpenSSH public key under name. Raises ValueError for a bad name or key."""
    if not _NAME.fullmatch(name):
        raise ValueError(f"key name {name!r} must be 1 to 32 letters, digits, '_' or '-'")
    _parse(public_key)
    suffix = "".join(secrets.choice(_SUFFIX_CHARS) for _ in range(_SUFFIX_LENGTH))
    return store.import_user_key(
        owner_id, name, f"{RESOURCE_PREFIX}-{name}-{suffix}", public_key.strip()
    )


def fingerprint(public_key: str) -> str:
    return _parse(public_key).fingerprint


def authorized_keys(text: str) -> list[str]:
    """Each OpenSSH public key in text, one per line, as an authorized_keys line.

    Raises ValueError naming the first line that is not a public key.
    """
    if "PRIVATE KEY" in text:
        raise ValueError("that is a private key. Paste the public key, from the .pub file")
    keys: list[str] = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            _key(line)
        except ValueError as exc:
            raise ValueError(f"line {number} is not an SSH public key: {exc}") from exc
        keys.append(" ".join(line.split()))
    if not keys:
        raise ValueError("paste one or more SSH public keys")
    return keys


def pasted_keys(text: str) -> tuple[list[str], list[str]]:
    """The public keys in a chat message as authorized_keys lines, and each broken one."""
    keys: list[str] = []
    broken: list[str] = []
    for kind, data, rest in _PASTED.findall(text):
        line = " ".join([kind, data, *rest.split()])
        try:
            _key(line)
        except ValueError as exc:
            broken.append(f"{kind} {data[:12]}…: {exc}")
            continue
        keys.append(line)
    return keys, broken


def _parse(public_key: str) -> paramiko.PKey:
    """Raises ValueError if public_key is not one OpenSSH public key."""
    try:
        return _key(public_key)
    except ValueError as exc:
        raise ValueError("not an OpenSSH public key") from exc


def _key(line: str) -> paramiko.PKey:
    """Raises ValueError saying what is wrong with line."""
    parts = line.split()
    if len(parts) < 2:
        raise ValueError("it needs a key type and the key data")
    try:
        data = base64.b64decode(parts[1], validate=True)
    except binascii.Error:
        data = b""
    try:
        return paramiko.PKey.from_type_string(parts[0], data)
    except paramiko.UnknownKeyType as exc:
        raise ValueError(f"{parts[0]!r} is not a key type") from exc
    except paramiko.SSHException as exc:
        raise ValueError(f"the key data is not a valid {parts[0]} key") from exc
