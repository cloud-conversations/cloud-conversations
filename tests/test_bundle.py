"""The bundle of prompts and testbed guidance."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from cloud_conversations.bundle import Bundle, BundleError

COMMITTED = Bundle(Path("bundle"), Path("vendor/testbed-skills"), {"chameleon": "Chameleon"})

# Each prompt the code reads, with values for its placeholders.
_PROMPTS = {
    ("build", "instructions"): {},
    ("build", "knowledge"): {},
    ("describe", "instructions"): {"now": "2026-10-19T12:00:00+00:00"},
    ("describe", "knowledge"): {},
    ("route", "instructions"): {},
    ("route", "versions"): {},
    ("route", "rules"): {},
    ("route", "no-description"): {},
    ("inventory", "instructions"): {
        "kinds": "  leases: ends", "common": "name", "made_by": "you", "now": "Friday 12:00",
    },
    ("answer", "instructions"): {"primary_section": "P", "supplementary_section": "S"},
}

_PLACEHOLDER = re.compile(
    r"\{(testbed|about|now|kinds|common|made_by|primary_section|supplementary_section)\}"
)


@pytest.mark.parametrize(("agent", "name"), sorted(_PROMPTS))
def test_each_committed_prompt_fills_every_placeholder(agent, name):
    text = COMMITTED.prompt("chameleon", agent, name, **_PROMPTS[(agent, name)])

    assert text.strip()
    assert _PLACEHOLDER.search(text) is None


def test_a_prompt_names_the_testbed_by_its_label(tmp_path):
    (tmp_path / "agents" / "route").mkdir(parents=True)
    (tmp_path / "agents" / "route" / "instructions.md").write_text("about {testbed}")
    (tmp_path / "testbeds" / "chameleon").mkdir(parents=True)
    (tmp_path / "testbeds" / "chameleon" / "about.md").write_text("A testbed.")

    labels = {"chameleon": "Chameleon"}
    text = Bundle(tmp_path, tmp_path, labels).prompt("chameleon", "route", "instructions")

    assert text == "about Chameleon"


def test_a_missing_file_is_named(tmp_path):
    with pytest.raises(BundleError) as raised:
        Bundle(tmp_path, tmp_path).prompt("chameleon", "build", "instructions")
    assert str(raised.value) == f"the bundle at {tmp_path} has no agents/build/instructions.md"


def test_the_digest_changes_when_a_file_does(tmp_path):
    (tmp_path / "agents").mkdir()
    prompt = tmp_path / "agents" / "route.md"
    prompt.write_text("route it")
    before = Bundle(tmp_path, tmp_path).digest()

    prompt.write_text("route me")

    assert Bundle(tmp_path, tmp_path).digest() != before


_REFERENCES = {
    "requirements": "Gather.", "choosing-hardware": "Choose.", "hardware": "Nodes.",
    "images": "Images.", "software": "Packages.",
}


def _skills(root: Path, **files: str) -> Path:
    folder = root / "skills" / "plugins" / "chameleon" / "skills" / "references"
    folder.mkdir(parents=True)
    for name, text in files.items():
        (folder / f"{name}.md").write_text(text)
    return root / "skills"


def test_each_stage_s_reference_file_follows_its_guidance(tmp_path):
    (tmp_path / "testbeds" / "chameleon" / "guidance").mkdir(parents=True)
    (tmp_path / "testbeds" / "chameleon" / "guidance" / "image.md").write_text("Ours.")
    skills = _skills(tmp_path, **_REFERENCES)

    assert Bundle(tmp_path, skills).guidance("chameleon") == {
        "hardware": "Gather.\n\nChoose.\n\nNodes.",
        "image": "Ours.\n\nImages.",
        "software": "Packages.",
    }


def test_a_missing_reference_file_is_named(tmp_path):
    skills = _skills(tmp_path)
    with pytest.raises(BundleError) as raised:
        Bundle(tmp_path, skills).reference("chameleon", "failures.md")
    assert str(raised.value) == f"the testbed skills at {skills} have no failures.md"


def test_a_testbed_testbed_skills_does_not_cover_gets_only_its_guidance(tmp_path):
    (tmp_path / "testbeds" / "fake" / "guidance").mkdir(parents=True)
    (tmp_path / "testbeds" / "fake" / "guidance" / "image.md").write_text("Ours.")
    _skills(tmp_path, **_REFERENCES)

    assert Bundle(tmp_path, tmp_path / "skills").guidance("fake") == {"image": "Ours."}


def test_the_digest_changes_when_a_reference_file_does(tmp_path):
    root = tmp_path / "bundle"
    root.mkdir()
    skills = _skills(tmp_path, failures="Retry.")
    before = Bundle(root, skills).digest()

    (skills / "plugins" / "chameleon" / "skills" / "references" / "failures.md").write_text("Stop.")

    assert Bundle(root, skills).digest() != before


def test_the_pinned_testbed_skills_has_every_reference_file_the_agents_read():
    assert set(COMMITTED.guidance("chameleon")) == {"hardware", "image", "software"}
    hardware = COMMITTED.guidance("chameleon")["hardware"]
    assert "\n\n# Requirements\n" in hardware and "\n\n# Choosing hardware\n" in hardware
    assert COMMITTED.reference("chameleon", "failures.md").startswith("# Failures")
    assert COMMITTED.reference("chameleon", "leases.md").startswith("# Leases")
