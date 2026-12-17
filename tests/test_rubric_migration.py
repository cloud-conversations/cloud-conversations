"""Migration 005, which moves stored checks to experiment-validator's format."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from alembic import command

import cloud_conversations.db.store as store
from cloud_conversations.schema.description import Requirement, Requirements
from cloud_conversations.schema.rubric import Check, CheckResult
from tests.conftest import alembic_config

_PATH = Path(__file__).parent.parent / "migrations" / "versions" / "005_rubric_format.py"
_SPEC = importlib.util.spec_from_file_location("rubric_format", _PATH)
assert _SPEC is not None and _SPEC.loader is not None
migration = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(migration)


def _upgraded(*checks: dict) -> list[dict]:
    return [new for _, new in migration.upgrade_rubric(list(checks), "here")]


def test_an_old_check_becomes_a_valid_new_one():
    (new,) = _upgraded({"id": "os", "kind": "os_release", "expected": "Ubuntu 24.04",
                        "comparator": "prefix", "from_requirement": "os_release"})
    assert Check.model_validate(new).expect == {"prefix": "Ubuntu 24.04"}


def test_a_true_or_false_check_written_as_a_word_becomes_true_or_false():
    (new,) = _upgraded({"id": "jq", "kind": "package_installed", "target": "jq",
                        "expected": "yes", "comparator": "eq"})
    assert new["expect"] == {"eq": True}


def test_a_number_written_as_text_becomes_a_number():
    (new,) = _upgraded({"id": "cpus", "kind": "cpu_count", "expected": "24",
                        "comparator": "gte"})
    assert new["expect"] == {"gte": 24}


def test_a_repository_check_names_its_folder_as_a_path():
    (new,) = _upgraded({"id": "repo", "kind": "git_head", "target": "hw",
                        "expected": "7fd1a60", "comparator": "prefix"})
    assert (new["path"], "target" in new) == ("hw", False)


def test_an_id_experiment_validator_refuses_is_renamed_in_the_results_too():
    rubric = [{"id": "py 3.12", "kind": "python_version", "expected": "3.12",
               "comparator": "version_eq"}]
    results = [{"check_id": "py 3.12", "kind": "python_version", "target": None,
                "expected": "3.12", "actual": "3.12.1", "passed": True}]
    checks = migration.upgrade_rubric(rubric, "here")

    (result,) = migration.upgrade_results(results, checks)
    assert (checks[0][1]["id"], result["check_id"]) == ("py-3-12", "py-3-12")


def test_two_checks_with_one_id_are_told_apart():
    new = _upgraded(
        {"id": "pkg", "kind": "package_installed", "target": "jq", "expected": True,
         "comparator": "eq"},
        {"id": "pkg", "kind": "package_installed", "target": "git", "expected": True,
         "comparator": "eq"},
    )
    assert [c["id"] for c in new] == ["pkg", "pkg-2"]


def test_a_result_takes_its_check_s_expect_and_keeps_what_was_measured():
    rubric = [{"id": "cpus", "kind": "cpu_count", "expected": "24", "comparator": "gte"}]
    results = [{"check_id": "cpus", "kind": "cpu_count", "target": None,
                "expected": "24", "actual": 48, "passed": True}]

    (result,) = migration.upgrade_results(results, migration.upgrade_rubric(rubric, "here"))
    assert CheckResult.model_validate(result) == CheckResult(
        check_id="cpus", kind="cpu_count", expect={"gte": 24}, measured=48, passed=True
    )


def test_a_value_with_no_new_form_stops_the_migration_and_names_the_check():
    with pytest.raises(RuntimeError, match="here, check 'cpus': 'lots' is not a number"):
        _upgraded({"id": "cpus", "kind": "cpu_count", "expected": "lots", "comparator": "gte"})


def test_stored_checks_and_results_survive_a_downgrade_and_upgrade(owner_a):
    rubric = [
        Check(id="os", kind="os_release", expect={"prefix": "Ubuntu 24.04"},
              from_requirement="os_release"),
        Check(id="repo", kind="git_head", path="hw", expect={"prefix": "7fd1a60"}),
    ]
    results = [
        CheckResult(check_id="os", kind="os_release", expect={"prefix": "Ubuntu 24.04"},
                    measured="Ubuntu 24.04", passed=True),
        CheckResult(check_id="repo", kind="git_head", path="hw", expect={"prefix": "7fd1a60"},
                    measured="", passed=False),
    ]
    requirements = Requirements(
        duration_hours=2,
        items=[Requirement(key="node_type", value="compute_skylake", source="stated")],
    )
    did, ver = store.create_description(owner_a, "conv-1", requirements, rubric)
    run_id = store.create_run(owner_a, did, ver, None)
    store.update_run(owner_a, run_id, results=results)

    command.downgrade(alembic_config(), "004")
    try:
        with store.transaction() as conn:
            row = conn.execute(
                "SELECT d.rubric, r.results FROM experiments.runs r"
                " JOIN experiments.experiment_descriptions d"
                " ON d.description_id = r.description_id AND d.version = r.description_version"
                " WHERE r.run_id = %s",
                [run_id],
            ).fetchone()
        assert row is not None
        assert row["rubric"][1] == {"id": "repo", "kind": "git_head", "target": "hw",
                             "comparator": "prefix", "expected": "7fd1a60",
                             "from_requirement": None}
        assert row["results"][0]["actual"] == "Ubuntu 24.04"
    finally:
        command.upgrade(alembic_config(), "head")

    assert store.get_description(owner_a, did, ver).rubric == rubric
    assert store.get_run(owner_a, run_id).results == results
