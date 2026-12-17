"""Measure a run's host against its rubric."""

from __future__ import annotations

import uuid
from typing import Any

from experiment_validator import build_probe_script, evaluate, parse_probe_output

import cloud_conversations.db.store as store
from cloud_conversations.adapter.errors import AdapterError
from cloud_conversations.config import DEFAULT_DNS_PROBE_HOST, Settings
from cloud_conversations.schema.rubric import Check, CheckResult, probe_rubric
from cloud_conversations.schema.runs import Connection


def measure(
    adapter: Any,
    site: str,
    host: str,
    user: str,
    rubric: list[Check],
    settings: Settings,
) -> list[CheckResult]:
    """Probe one host and evaluate each check, in rubric order.

    An adapter error fails every check.
    """
    descriptor = adapter.capabilities().site(site)
    dns_host = descriptor.dns_probe_host if descriptor else DEFAULT_DNS_PROBE_HOST
    probed = probe_rubric(rubric, dns_host, settings.venv_dir)
    try:
        result = adapter.ssh_exec(
            site, host, user, build_probe_script(probed), timeout_s=settings.probe_s
        )
    except AdapterError:
        facts, reachable = {}, False
    else:
        facts, reachable = parse_probe_output(result.stdout), True

    by_id = {r.check.id: r for r in evaluate(probed, facts, ssh_reachable=reachable)}
    return [
        CheckResult(
            check_id=check.id,
            kind=check.kind,
            target=check.target,
            path=check.path,
            expect=check.expect,
            measured=by_id[check.id].measured,
            passed=by_id[check.id].passed is True,
        )
        for check in rubric
    ]


def validate_run(
    run_id: uuid.UUID,
    owner_id: str,
    adapter: Any,
    site: str,
    rubric: list[Check],
    connection: Connection,
    settings: Settings,
) -> list[CheckResult]:
    """Probe the host and record the rubric's results."""
    results = measure(adapter, site, connection.host, connection.user, rubric, settings)

    for r in results:
        store.append_event(run_id, "validator", "check_observed", r.model_dump())

    failed = [r.check_id for r in results if not r.passed]
    store.update_run(owner_id, run_id, results=results)
    store.append_event(
        run_id,
        "validator",
        "validation_completed",
        {"checks": len(results), "failed": failed},
    )
    return results
