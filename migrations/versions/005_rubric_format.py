"""experiment-validator's check format for rubrics and results

Revision ID: 005
Revises: 004
Create Date: 2026-12-16
"""
from __future__ import annotations

import json
import re
from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "005"
down_revision = "004"
branch_labels = None
depends_on = None

_INT_KINDS = frozenset({"cpu_count", "mem_gb", "disk_gb", "gpu_count"})
_BOOL_KINDS = frozenset({
    "ssh_reachable", "dns_resolves", "package_installed", "docker_running", "docker_gpu",
    "container_running", "port_listening",
})
_DEFAULT_KINDS = frozenset({
    "ssh_reachable", "dns_resolves", "cpu_arch", "cpu_count", "mem_gb", "disk_gb",
    "os_release", "kernel", "gpu_model", "gpu_count",
})
# Kinds the code before this revision knows.
_OLD_KINDS = _DEFAULT_KINDS | {
    "package_installed", "python_version", "pip_package", "node_version", "npm_package",
    "docker_running", "docker_gpu", "container_running", "port_listening", "git_head",
}
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
_VERSION = re.compile(r"v?[0-9]+(\.[0-9]+)*")


_RUBRICS = "SELECT description_id, version, rubric FROM experiments.experiment_descriptions"
_SET_RUBRIC = (
    "UPDATE experiments.experiment_descriptions SET rubric = CAST(:rubric AS jsonb)"
    " WHERE description_id = :description_id AND version = :version"
)
_SET_RESULTS = (
    "UPDATE experiments.runs SET results = CAST(:results AS jsonb) WHERE run_id = :run_id"
)


def upgrade() -> None:
    conn = op.get_bind()
    renamed: dict[tuple[str, int], list[tuple[str, dict[str, Any]]]] = {}
    for description_id, version, rubric in conn.execute(sa.text(_RUBRICS)).fetchall():
        pairs = upgrade_rubric(rubric, f"description {description_id} version {version}")
        renamed[(str(description_id), version)] = pairs
        conn.execute(sa.text(_SET_RUBRIC), {
            "rubric": json.dumps([new for _, new in pairs]),
            "description_id": description_id,
            "version": version,
        })

    for run_id, description_id, version, results in conn.execute(sa.text(
        "SELECT run_id, description_id, description_version, results FROM experiments.runs"
        " WHERE results IS NOT NULL"
    )).fetchall():
        checks = renamed.get((str(description_id), version), [])
        conn.execute(sa.text(_SET_RESULTS), {
            "results": json.dumps(upgrade_results(results, checks)), "run_id": run_id,
        })


def downgrade() -> None:
    conn = op.get_bind()
    for description_id, version, rubric in conn.execute(sa.text(_RUBRICS)).fetchall():
        conn.execute(sa.text(_SET_RUBRIC), {
            "rubric": json.dumps([_downgrade_check(c) for c in rubric if c["kind"] in _OLD_KINDS]),
            "description_id": description_id,
            "version": version,
        })
    for run_id, results in conn.execute(sa.text(
        "SELECT run_id, results FROM experiments.runs WHERE results IS NOT NULL"
    )).fetchall():
        old = [_downgrade_result(r) for r in results if r["kind"] in _OLD_KINDS]
        conn.execute(sa.text(_SET_RESULTS), {"results": json.dumps(old), "run_id": run_id})


def upgrade_rubric(rubric: list[dict[str, Any]], where: str) -> list[tuple[str, dict[str, Any]]]:
    """Each check's old id, with the check in the new format."""
    pairs: list[tuple[str, dict[str, Any]]] = []
    seen: set[str] = set()
    for old in rubric:
        new = {k: v for k, v in old.items() if k not in ("expected", "comparator", "id")}
        new["id"] = _unique_id(old["id"], old["kind"], seen)
        try:
            new["expect"] = _expect(old["kind"], old["comparator"], old["expected"])
        except ValueError as exc:
            raise RuntimeError(f"{where}, check {old['id']!r}: {exc}") from None
        if old["kind"] == "git_head":
            new["path"] = new.pop("target", None)
        pairs.append((old["id"], new))
    return pairs


def upgrade_results(
    results: list[dict[str, Any]], checks: list[tuple[str, dict[str, Any]]]
) -> list[dict[str, Any]]:
    in_order = len(results) == len(checks) and all(
        r["check_id"] == old_id for r, (old_id, _) in zip(results, checks, strict=True)
    )
    by_id = {old_id: check for old_id, check in reversed(checks)}
    upgraded = []
    for n, old in enumerate(results):
        check = checks[n][1] if in_order else by_id.get(old["check_id"])
        new = {k: v for k, v in old.items() if k not in ("expected", "actual")}
        new["measured"] = old.get("actual")
        if check is None:
            new["expect"] = {"eq": old.get("expected")}
        else:
            new["check_id"] = check["id"]
            new["expect"] = check["expect"]
        if old["kind"] == "git_head":
            new["path"] = new.pop("target", None)
        upgraded.append(new)
    return upgraded


def _unique_id(old: str, kind: str, seen: set[str]) -> str:
    base = old if _ID.fullmatch(old) else re.sub(r"[^A-Za-z0-9_-]+", "-", old).lstrip("-_")
    base = base or kind
    new, n = base, 1
    while new in seen or (new in _DEFAULT_KINDS and new != kind):
        n += 1
        new = f"{base}-{n}"
    seen.add(new)
    return new


def _expect(kind: str, comparator: str, expected: Any) -> dict[str, Any]:
    if kind in _BOOL_KINDS:
        return {"eq": _bool(expected)}
    if kind in _INT_KINDS:
        number = _number(expected)
        if comparator in ("gte", "version_gte"):
            return {"gte": number}
        if float(number).is_integer():
            return {"eq": int(number)}
        raise ValueError(f"{expected!r} is not a whole number")
    text = str(expected).lower() if isinstance(expected, bool) else str(expected)
    if comparator == "gte":
        comparator = "version_gte"
    if comparator in ("version_eq", "version_gte"):
        found = _VERSION.search(text)
        if found is None:
            raise ValueError(f"{expected!r} is not a version")
        text = found.group(0)
    return {comparator: text}


def _bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    word = str(value).strip().lower()
    if word in ("true", "yes", "1"):
        return True
    if word in ("false", "no", "0"):
        return False
    raise ValueError(f"{value!r} is not true or false")


def _number(value: Any) -> int | float:
    if isinstance(value, int | float) and not isinstance(value, bool):
        return value
    try:
        number = float(str(value).strip())
    except ValueError:
        raise ValueError(f"{value!r} is not a number") from None
    return int(number) if number.is_integer() else number


def _downgrade_check(new: dict[str, Any]) -> dict[str, Any]:
    old = {k: v for k, v in new.items() if k not in ("expect", "stage", "description", "path")}
    ((old["comparator"], old["expected"]),) = new["expect"].items()
    if new["kind"] == "git_head":
        old["target"] = new.get("path")
    return old


def _downgrade_result(new: dict[str, Any]) -> dict[str, Any]:
    old = {k: v for k, v in new.items() if k not in ("expect", "measured", "path")}
    old["expected"] = next(iter(new["expect"].values()))
    old["actual"] = new.get("measured")
    if new["kind"] == "git_head":
        old["target"] = new.get("path")
    return old
