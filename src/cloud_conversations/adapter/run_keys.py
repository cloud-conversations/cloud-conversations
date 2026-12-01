"""Other people's public keys on a run's host."""

from __future__ import annotations

import uuid

import cloud_conversations.db.store as store
from cloud_conversations import audit
from cloud_conversations.adapter.errors import FatalError
from cloud_conversations.adapter.protocol import TestbedAdapter
from cloud_conversations.schema.runs import Connection

_ADD = """umask 077; mkdir -p ~/.ssh; f=~/.ssh/authorized_keys; touch "$f"
[ -z "$(tail -c1 "$f")" ] || echo >> "$f"
while IFS= read -r k; do grep -qxF "$k" "$f" || printf '%s\\n' "$k" >> "$f"; done <<'END_KEYS'
{keys}
END_KEYS"""


def add(owner_id: str, run_id: uuid.UUID, keys: dict[str, str]) -> uuid.UUID:
    """Add public keys by fingerprint to the run, and record the user's decision."""
    with store.transaction() as conn:
        request_id = audit.added_keys(owner_id, run_id, list(keys), conn)
        store.add_run_keys(run_id, keys, conn)
    return request_id


def install(
    adapter: TestbedAdapter,
    site: str,
    run_id: uuid.UUID,
    connection: Connection,
    timeout_s: float,
) -> None:
    """Add the run's keys that are not installed yet to the host's authorized_keys."""
    pending = [k for k in store.run_keys(run_id) if k.installed_at is None]
    if not pending:
        return
    command = _ADD.format(keys="\n".join(k.public_key for k in pending))
    result = adapter.ssh_exec(site, connection.host, connection.user, command, timeout_s)
    if result.exit_code != 0:
        raise FatalError(
            f"could not add SSH keys on {connection.host}: {result.stderr.strip()}",
            code="command_failed",
        )
    store.record_keys_installed(run_id, [k.fingerprint for k in pending])
