"""Other people's SSH keys on a run's host, against the fake adapter."""

from __future__ import annotations

import uuid

import psycopg
import pytest

import cloud_conversations.db.store as store
from cloud_conversations import audit
from cloud_conversations.adapter import user_key
from cloud_conversations.adapter.fake import FAKE_KEYPAIR, FakeAdapter, FakeInstance
from cloud_conversations.api import app as api
from cloud_conversations.audit import audited
from cloud_conversations.runner import sequential
from cloud_conversations.worker import runs
from tests.conftest import ALICE, BM_SITE, BOBS_KEY, BOBS_OTHER_KEY, FAST, TEST_DB_URL

pytestmark = pytest.mark.usefixtures("logged_in")

BOBS = user_key.fingerprint(BOBS_KEY)
BOBS_OTHER = user_key.fingerprint(BOBS_OTHER_KEY)


def _planned(owner: str, requirements, rubric, adapter: FakeAdapter) -> uuid.UUID:
    did, version = store.create_description(owner, "conv-keys", requirements, rubric)
    return sequential.plan_run(
        owner_id=owner, description_id=did, version=version, project_id=None,
        keypair=FAKE_KEYPAIR, adapter=adapter, site=BM_SITE, settings=FAST.defaults,
    )


def _host(adapter: FakeAdapter, run_id: uuid.UUID) -> FakeInstance:
    return next(i for i in adapter.instances.values() if i.run_id == run_id)


@pytest.fixture()
def built(owner_a, bm_requirements, bm_rubric, fake_adapter, monkeypatch) -> uuid.UUID:
    """Alice's passed run, holding its host, which the API reaches through fake_adapter."""
    run_id = _planned(owner_a, bm_requirements, bm_rubric, fake_adapter)
    sequential.execute(run_id, fake_adapter, FAST.defaults)
    monkeypatch.setattr(
        api.credentials, "build_adapter", lambda site, config, user=None: audited(fake_adapter)
    )
    return run_id


def test_a_key_added_before_the_build_is_installed_once_the_host_answers(
    owner_a, bm_requirements, bm_rubric, fake_adapter
):
    run_id = _planned(owner_a, bm_requirements, bm_rubric, fake_adapter)
    store.add_run_keys(run_id, {BOBS: BOBS_KEY})

    sequential.execute(run_id, fake_adapter, FAST.defaults)

    assert [(k.fingerprint, k.installed_at is not None) for k in store.run_keys(run_id)] == [
        (BOBS, True)
    ]
    assert [e.payload for e in store.read_events(owner_a, run_id) if e.kind == "ssh_key_added"] == [
        {"v": 1, "fingerprint": BOBS, "comment": "bob@example.org"}
    ]


def test_a_key_added_after_the_build_goes_on_the_host(client, built, fake_adapter):
    added = client.post(f"/runs/{built}/ssh-keys", json={"public_keys": BOBS_KEY}, headers=ALICE)

    assert added.status_code == 201
    assert added.json() == [{"fingerprint": BOBS, "comment": "bob@example.org", "installed": True}]
    assert _host(fake_adapter, built).authorized_keys == [BOBS_KEY]


def test_adding_keys_is_recorded_as_a_decision_its_testbed_call_and_run_events(
    client, built, owner_a
):
    client.post(
        f"/runs/{built}/ssh-keys", json={"public_keys": f"{BOBS_KEY}\n{BOBS_OTHER_KEY}\n"},
        headers=ALICE,
    )

    with psycopg.connect(TEST_DB_URL) as conn:
        (request_id, *decision), = conn.execute(
            "SELECT request_id, step, run_id, detail FROM audit.decisions "
            "WHERE action = 'add_ssh_keys'"
        ).fetchall()
        calls = conn.execute(
            "SELECT operation, run_id, outcome FROM audit.testbed_calls WHERE request_id = %s "
            "ORDER BY seq",
            [request_id],
        ).fetchall()
    assert decision == ["confirmed", built, {"fingerprints": [BOBS, BOBS_OTHER]}]
    assert calls == [("ssh_exec", built, "started"), ("ssh_exec", built, "ok")]
    added = [e.payload for e in store.read_events(owner_a, built) if e.kind == "ssh_key_added"]
    assert sorted(added, key=lambda p: p["comment"]) == [
        {"v": 1, "fingerprint": BOBS, "comment": "bob@example.org"},
        {"v": 1, "fingerprint": BOBS_OTHER, "comment": "bob@laptop.example.org"},
    ]


def test_keys_added_while_the_run_is_built_wait_for_its_host(
    client, owner_a, bm_requirements, bm_rubric, fake_adapter
):
    run_id = _planned(owner_a, bm_requirements, bm_rubric, fake_adapter)

    added = client.post(f"/runs/{run_id}/ssh-keys", json={"public_keys": BOBS_KEY}, headers=ALICE)

    assert added.status_code == 201
    assert added.json() == [
        {"fingerprint": BOBS, "comment": "bob@example.org", "installed": False}
    ]


def test_a_bad_key_is_refused_with_what_is_wrong_and_nothing_is_added(client, built):
    pasted = f"{BOBS_KEY}\nssh-rsa {BOBS_KEY.split()[1]} bob@example.org"

    refused = client.post(f"/runs/{built}/ssh-keys", json={"public_keys": pasted}, headers=ALICE)

    assert (refused.status_code, refused.json()) == (
        422,
        {"detail": "line 2 is not an SSH public key: the key data is not a valid ssh-rsa key"},
    )
    assert store.run_keys(built) == []


def test_keys_for_a_run_that_no_longer_holds_its_host_are_refused(client, built, fake_adapter):
    sequential.teardown(built, fake_adapter)

    refused = client.post(f"/runs/{built}/ssh-keys", json={"public_keys": BOBS_KEY}, headers=ALICE)

    assert (refused.status_code, refused.json()) == (
        409, {"detail": f"run {built} has no host to log in to"}
    )


def _chat_notices(client, thread_id) -> list[str]:
    messages = client.get(f"/threads/{thread_id}", headers=ALICE).json()["messages"]
    return [m["text"] for m in messages if m["kind"] == "notice" and "ssh" in m["text"].lower()]


def test_a_key_pasted_in_the_chat_is_added_to_its_builds(client):
    thread_id = client.post("/threads", headers=ALICE).json()["thread_id"]

    client.post(
        f"/threads/{thread_id}/messages", json={"text": f"the key to add: {BOBS_KEY}"},
        headers=ALICE,
    )

    assert _chat_notices(client, thread_id) == [
        f"Added SSH key {BOBS} (bob@example.org) to this chat's builds."
    ]


def test_a_cut_off_key_in_the_chat_is_named(client):
    thread_id = client.post("/threads", headers=ALICE).json()["thread_id"]
    data = BOBS_KEY.split()[1]

    client.post(
        f"/threads/{thread_id}/messages", json={"text": f"ssh-ed25519 {data[:30]}"},
        headers=ALICE,
    )

    assert _chat_notices(client, thread_id) == [
        f"ssh-ed25519 {data[:12]}…: the key data is not a valid ssh-ed25519 key. "
        "Paste the whole public key on one line."
    ]


def test_a_key_pasted_in_the_chat_goes_on_its_running_host(client, built, fake_adapter, owner_a):
    thread = store.create_thread(owner_a, "a chat")
    description_id = store.get_run(owner_a, built).description_id
    store.update_thread(owner_a, thread.thread_id, description_id=description_id)

    client.post(
        f"/threads/{thread.thread_id}/messages", json={"text": BOBS_KEY}, headers=ALICE
    )

    assert _host(fake_adapter, built).authorized_keys == [BOBS_KEY]
    assert [(k.fingerprint, k.installed_at is not None) for k in store.run_keys(built)] == [
        (BOBS, True)
    ]


def test_a_build_adds_the_keys_pasted_earlier_in_its_chat(
    owner_a, bm_requirements, bm_rubric, fake_adapter, monkeypatch
):
    monkeypatch.setattr(runs.credentials, "build_adapter", lambda *args, **kwargs: fake_adapter)
    thread = store.create_thread(owner_a, "a chat", ssh_key_ref=FAKE_KEYPAIR)
    store.append_message(
        thread.thread_id, "user", "user", f"the key to add: {BOBS_KEY}", owner_id=owner_a
    )
    did, version = store.create_description(
        owner_a, "conv-keys", bm_requirements.model_copy(update={"site": BM_SITE}), bm_rubric
    )
    request_id = audit.approved(owner_a, "web", description_id=did, version=version)
    store.enqueue_job(owner_a, thread.thread_id, "build", {
        "description_id": str(did), "version": version, "request_id": str(request_id),
    })
    job = store.claim_job(["build"], 60)
    assert job is not None

    runs.build_experiment(job, FAST)

    (run,) = store.runs_for_description(owner_a, did)
    assert _host(fake_adapter, run.run_id).authorized_keys == [BOBS_KEY]
    assert [(k.fingerprint, k.installed_at is not None) for k in store.run_keys(run.run_id)] == [
        (BOBS, True)
    ]
