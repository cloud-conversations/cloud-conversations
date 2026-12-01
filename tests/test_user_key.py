"""Imported public keys and the keypair name each is given."""

from __future__ import annotations

import re

import paramiko
import pytest

from cloud_conversations.adapter import user_key
from tests.conftest import BOBS_KEY, BOBS_OTHER_KEY


@pytest.fixture()
def public_key() -> str:
    return f"ssh-rsa {paramiko.RSAKey.generate(2048).get_base64()} me@laptop"


def test_an_imported_key_gets_a_prefixed_keypair_name_with_a_random_suffix(owner_a, public_key):
    key = user_key.import_key(owner_a, "laptop", public_key + "\n")

    assert re.fullmatch(r"cc-laptop-[a-z0-9]{6}", key.keypair_name)
    assert key.public_key == public_key


def test_importing_a_name_again_replaces_the_key_and_keeps_the_keypair_name(owner_a, public_key):
    first = user_key.import_key(owner_a, "laptop", public_key)
    replacement = f"ssh-rsa {paramiko.RSAKey.generate(2048).get_base64()} me@laptop"

    second = user_key.import_key(owner_a, "laptop", replacement)

    assert second.keypair_name == first.keypair_name
    assert second.public_key == replacement


def test_a_name_nova_would_refuse_is_rejected(owner_a, public_key):
    with pytest.raises(ValueError) as raised:
        user_key.import_key(owner_a, "my.laptop", public_key)
    assert str(raised.value) == (
        "key name 'my.laptop' must be 1 to 32 letters, digits, '_' or '-'"
    )


def test_a_private_key_is_not_a_public_key(owner_a):
    with pytest.raises(ValueError) as raised:
        user_key.import_key(owner_a, "laptop", "-----BEGIN OPENSSH PRIVATE KEY-----\nb3Blbg==\n")
    assert str(raised.value) == "not an OpenSSH public key"


def test_each_pasted_key_becomes_one_authorized_keys_line():
    pasted = f"\n  {BOBS_KEY.replace(' ', '   ')}\r\n\n{BOBS_OTHER_KEY}\n"

    assert user_key.authorized_keys(pasted) == [BOBS_KEY, BOBS_OTHER_KEY]


@pytest.mark.parametrize(
    ("pasted", "said"),
    [
        (
            f"{BOBS_KEY}\nssh-foo {BOBS_KEY.split()[1]}",
            "line 2 is not an SSH public key: 'ssh-foo' is not a key type",
        ),
        (
            f"ssh-rsa {BOBS_KEY.split()[1]} bob@example.org",
            "line 1 is not an SSH public key: the key data is not a valid ssh-rsa key",
        ),
        ("ssh-ed25519", "line 1 is not an SSH public key: it needs a key type and the key data"),
        (
            "-----BEGIN OPENSSH PRIVATE KEY-----\nb3Blbg==\n-----END OPENSSH PRIVATE KEY-----",
            "that is a private key. Paste the public key, from the .pub file",
        ),
    ],
)
def test_pasted_text_that_is_not_a_public_key_is_refused_with_what_is_wrong(pasted, said):
    with pytest.raises(ValueError) as raised:
        user_key.authorized_keys(pasted)
    assert str(raised.value) == said


def test_keys_pasted_in_a_message_are_found_and_talk_about_key_types_is_not():
    other_type, other_data, _ = BOBS_OTHER_KEY.split(maxsplit=2)
    message = (
        f"the key to add: {BOBS_KEY}\n"
        f"and this one {other_type} {other_data}\n"
        "do I need ssh-rsa or ssh-ed25519?"
    )

    assert user_key.pasted_keys(message) == ([BOBS_KEY, f"{other_type} {other_data}"], [])


def test_a_cut_off_key_in_a_message_is_reported():
    data = BOBS_KEY.split()[1]

    assert user_key.pasted_keys(f"add ssh-ed25519 {data[:30]}") == (
        [], [f"ssh-ed25519 {data[:12]}…: the key data is not a valid ssh-ed25519 key"]
    )
