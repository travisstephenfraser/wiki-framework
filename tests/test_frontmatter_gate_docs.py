"""Fork-local skill-text pins: the frontmatter parse gate, and the retired numeric provenance block.

Skill text is the only enforcement a skill has. An upstream merge that resolves a skill file
toward upstream would drop the gate step, or restore the numeric ``provenance:`` template that
this fork retired on 2026-09-09, and nothing else would notice. These tests make that loud.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

SKILLS = Path(__file__).resolve().parents[1] / ".skills"
WRITE_SKILLS = ["wiki-update", "wiki-ingest", "wiki-capture", "cross-linker"]


def _read(rel: str) -> str:
    return (SKILLS / rel).read_text(encoding="utf-8")


def test_llm_wiki_defines_the_gate() -> None:
    text = _read("llm-wiki/SKILL.md")
    assert "## Frontmatter Parse Gate (fork-local)" in text
    assert "obsidian_wiki/frontmatter_check.py" in text
    assert "A checker that did not run is not a pass." in text


@pytest.mark.parametrize("skill", WRITE_SKILLS)
def test_write_skills_run_the_gate(skill: str) -> None:
    assert "Frontmatter Parse Gate" in _read(f"{skill}/SKILL.md")


def test_quick_capture_runs_the_gate_because_raw_is_never_committed() -> None:
    text = _read("wiki-capture/SKILL.md")
    quick = text[text.index("## Quick Mode") : text.index("## Full Mode")]
    assert "Frontmatter Parse Gate" in quick
    assert "gitignored" in quick


# A numeric provenance block: `provenance:` on its own line followed by an indented
# extracted/inferred/ambiguous fraction. A narrative `provenance:` line stays allowed.
_NUMERIC_BLOCK = re.compile(
    r"^\s*provenance:\s*\n\s+(extracted|inferred|ambiguous):", re.M
)


@pytest.mark.parametrize(
    "path",
    sorted(p for p in SKILLS.rglob("*.md")),
    ids=lambda p: str(p.relative_to(SKILLS)),
)
def test_no_skill_template_emits_a_numeric_provenance_block(path: Path) -> None:
    assert not _NUMERIC_BLOCK.search(path.read_text(encoding="utf-8")), path


def test_numeric_block_detector_is_not_vacuous() -> None:
    assert _NUMERIC_BLOCK.search(
        "---\nprovenance:\n  extracted: 0.8\n  inferred: 0.2\n---\n"
    )
    assert not _NUMERIC_BLOCK.search("provenance: extracted from 12 memory files\n")


def test_quick_capture_does_not_ask_for_provenance_fractions() -> None:
    assert "provenance.extracted" not in _read("wiki-capture/SKILL.md")
    assert "extracted + inferred" not in _read("wiki-capture/references/RAW-FORMAT.md")
