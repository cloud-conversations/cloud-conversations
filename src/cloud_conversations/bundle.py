"""Prompts and testbed text, read from the bundle directory and testbed-skills."""

from __future__ import annotations

import functools
import hashlib
from dataclasses import dataclass, field
from pathlib import Path

from cloud_conversations.config import load_config

# The stages a testbed can give guidance for.
GUIDANCE_STAGES = ("hardware", "image", "software")

# The testbed-skills reference files read after each stage's guidance, in order.
_REFERENCES = {
    "hardware": ("requirements.md", "choosing-hardware.md", "hardware.md"),
    "image": ("images.md",),
    "software": ("software.md",),
}


class BundleError(Exception):
    """A file is missing from the bundle or testbed-skills."""


@dataclass(frozen=True)
class Bundle:
    root: Path
    # A testbed-skills checkout.
    skills: Path
    # Testbed name to its label in prompts.
    labels: dict[str, str] = field(default_factory=dict)

    def prompt(self, testbed: str, agent: str, name: str, **values: str) -> str:
        """agents/<agent>/<name>.md, with {testbed}, {about} and each of values filled in."""
        text = self._read(Path("agents", agent, f"{name}.md"))
        filled = {"testbed": self.labels.get(testbed, testbed), "about": self.about(testbed)}
        for key, value in {**filled, **values}.items():
            text = text.replace("{" + key + "}", value)
        return text

    def about(self, testbed: str) -> str:
        return self._read(Path("testbeds", testbed, "about.md")).strip()

    def guidance(self, testbed: str) -> dict[str, str]:
        """The testbed's guidance text, then its reference files, by stage."""
        found = {}
        for stage in GUIDANCE_STAGES:
            path = self.root / "testbeds" / testbed / "guidance" / f"{stage}.md"
            parts = [path.read_text().strip() if path.is_file() else ""]
            parts += [self.reference(testbed, name) for name in _REFERENCES[stage]]
            text = "\n\n".join(part for part in parts if part)
            if text:
                found[stage] = text
        return found

    def reference(self, testbed: str, name: str) -> str:
        """A testbed-skills reference file for the testbed.

        Returns "" if testbed-skills has no plugin for the testbed.
        """
        folder = self.skills / "plugins" / testbed / "skills" / "references"
        if not folder.is_dir():
            return ""
        try:
            return (folder / name).read_text().strip()
        except FileNotFoundError as exc:
            raise BundleError(f"the testbed skills at {self.skills} have no {name}") from exc

    def digest(self) -> str:
        """SHA-256 of every prompt, guidance and reference file."""
        files = [(p.relative_to(self.root), p) for p in sorted(self.root.rglob("*.md"))]
        files += [
            (Path("skills", p.relative_to(self.skills)), p)
            for p in sorted(self.skills.glob("plugins/*/skills/references/*.md"))
        ]
        hashed = hashlib.sha256()
        for name, path in files:
            text = path.read_bytes()
            hashed.update(f"{name}\0{len(text)}\0".encode())
            hashed.update(text)
        return hashed.hexdigest()

    def _read(self, relative: Path) -> str:
        try:
            return (self.root / relative).read_text()
        except FileNotFoundError as exc:
            raise BundleError(f"the bundle at {self.root} has no {relative}") from exc


@functools.lru_cache(maxsize=1)
def default() -> Bundle:
    """The bundle the config file names, read once per process."""
    config = load_config()
    skills = Path(config.service.skills_dir)
    if not (skills / "plugins").is_dir():
        raise BundleError(
            f"testbed-skills is missing from {skills}; run git submodule update --init"
        )
    return Bundle(
        Path(config.service.bundle_dir),
        skills,
        {name: config.label(name) for name in config.adapters},
    )
