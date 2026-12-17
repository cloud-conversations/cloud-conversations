"""The rubric's checks and their results."""

from __future__ import annotations

from typing import Any, Literal

from experiment_validator import Rubric, RubricError, parse_rubric
from experiment_validator.rubric import KINDS
from pydantic import BaseModel, field_validator, model_validator

from cloud_conversations.environment.items import HOME_PATH
from cloud_conversations.schema.description import Note

# Every experiment-validator kind but those that run a command or read the environment.
CHECK_KINDS: tuple[str, ...] = tuple(kind for kind in KINDS if kind not in ("command", "env_var"))

COMPARATORS: tuple[str, ...] = tuple(
    sorted({comparator for kind in CHECK_KINDS for comparator in KINDS[kind].expect})
)

# Facts the install puts on the host.
SOFTWARE_KINDS: frozenset[str] = frozenset({
    "package_installed",
    "python_version",
    "pip_package",
    "node_version",
    "npm_package",
    "docker_running",
    "docker_gpu",
    "container_running",
    "port_listening",
    "git_head",
})

# Each comparator, as the user reads it.
COMPARATOR_WORDS = {
    "eq": "is",
    "gte": "is at least",
    "prefix": "starts with",
    "contains": "contains",
    "version_eq": "is version",
    "version_gte": "is at least version",
    "gpus": "lists this many GPUs:",
    "kind": "is a",
}


class Check(BaseModel):
    """One rubric entry: a verifiable condition that defines run success."""

    id: str
    stage: Literal["env_setup", "artifact_build"] = "env_setup"
    # One sentence. Built from the check if missing.
    description: Note | None = None
    kind: str
    # One comparator and its value, as in {"gte": 2}.
    expect: dict[str, Any]
    from_requirement: str | None = None
    # What a software check measures, such as a package name.
    target: str | None = None
    # A file or folder under the home directory.
    path: str | None = None

    @field_validator("kind", mode="before")
    @classmethod
    def _known_kind(cls, value: Any) -> Any:
        if value not in CHECK_KINDS:
            raise ValueError(
                f"{value!r} is not a check kind; remove this check, or set its kind to one of "
                f"{', '.join(CHECK_KINDS)}"
            )
        return value

    @field_validator("target", mode="before")
    @classmethod
    def _number_as_text(cls, value: Any) -> Any:
        return str(value) if isinstance(value, int) and not isinstance(value, bool) else value

    @model_validator(mode="after")
    def _valid(self) -> Check:
        if self.path is not None and not HOME_PATH.fullmatch(self.path):
            raise ValueError(
                f"set the {self.kind} check's path to a file or folder under the home directory"
            )
        if self.description is None:
            said = ", ".join(f"{COMPARATOR_WORDS.get(c, c)} {v}" for c, v in self.expect.items())
            self.description = f"{self.fact()} {said}".strip()
        try:
            parse_rubric({"checks": [self.entry()]})
        except RubricError as exc:
            raise ValueError(str(exc)) from None
        return self

    @property
    def comparator(self) -> str:
        return next(iter(self.expect))

    @property
    def expected(self) -> Any:
        return next(iter(self.expect.values()))

    def entry(self) -> dict[str, Any]:
        """The check as an experiment-validator rubric entry."""
        return self.model_dump(exclude={"from_requirement"}, exclude_none=True)

    def fact(self) -> str:
        """The probe's name for the fact this check reads."""
        return fact_name(self.kind, self.target or self.path)


def probe_rubric(checks: list[Check], dns_host: str, venv_dir: str) -> Rubric:
    """The checks as a rubric for experiment-validator's probe. Raises RubricError."""
    return parse_rubric({
        "python": f"~/{venv_dir}/bin/python",
        "dns_host": dns_host,
        "checks": [check.entry() for check in checks],
    })


def fact_name(kind: str, subject: str | None) -> str:
    return kind if subject is None else f"{kind} {subject}"


class CheckResult(BaseModel):
    """Result of one rubric check, stored in the runs.results JSONB array."""

    check_id: str
    kind: str
    target: str | None = None
    path: str | None = None
    expect: dict[str, Any]
    measured: Any
    passed: bool
