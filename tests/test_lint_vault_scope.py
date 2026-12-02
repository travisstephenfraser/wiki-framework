"""Fork-local lint scope fixes (2026-12-01).

On the real vault the CLI's status was stuck at "fail" on false findings, so a new failure class
could not show in it: 9 of its 10 broken links pointed at pages that exist in ``_archives/`` or
``_meta/`` (Obsidian resolves them; lint only looked for targets among the pages it scans), and
the vault-root ``CLAUDE.md`` (agent instructions, not a wiki page) was reported as missing
frontmatter, missing a summary, an orphan, and a trust-ledger error. Separately, 38 pages carried
``sources: []`` and passed the required-field check because it only tests that the key exists.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from obsidian_wiki.lint import lint_vault
from obsidian_wiki.trust import (
    build_trust_ledger,
    check_trust_ledger,
    write_trust_ledger,
)


def _write(vault: Path, rel: str, text: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _page(
    vault: Path, rel: str, *, sources: str = "[manual]", body: str = "", extra: str = ""
) -> None:
    _write(
        vault,
        rel,
        "---\n"
        f"title: {Path(rel).stem}\n"
        "category: concepts\n"
        "tags: [test]\n"
        f"sources: {sources}\n"
        f"{extra}"
        "summary: A page.\n"
        "created: 2026-07-01\n"
        "updated: 2026-07-01\n"
        "base_confidence: 0.8\n"
        "lifecycle: draft\n"
        f"---\n# {Path(rel).stem}\n{body}\n",
    )


# --- links into _archives/ and _meta/ resolve -------------------------------------------------


def test_links_into_archives_and_meta_are_not_broken(tmp_path: Path) -> None:
    _page(
        tmp_path,
        "concepts/a.md",
        body="[[old-thread]] and [[machine-parity]] and [[b]]",
    )
    _page(tmp_path, "concepts/b.md", body="[[a]]")
    _write(tmp_path, "_archives/old-thread.md", "# archived\n")
    _write(tmp_path, "_meta/machine-parity.md", "# meta\n")

    report = lint_vault(tmp_path, require_trust_ledger=False)

    assert report["findings"]["broken_links"] == []


def test_a_genuinely_missing_target_is_still_broken(tmp_path: Path) -> None:
    _page(tmp_path, "concepts/a.md", body="[[ghost]] [[old-thread]]")
    _write(tmp_path, "_archives/old-thread.md", "# archived\n")

    report = lint_vault(tmp_path, require_trust_ledger=False)

    assert report["findings"]["broken_links"] == [
        {"page": "concepts/a.md", "target": "ghost"}
    ]
    assert report["status"] == "fail"


def test_relationship_target_in_archives_resolves(tmp_path: Path) -> None:
    rel = 'relationships:\n  - target: "[[old-thread]]"\n    type: related_to\n'
    _page(tmp_path, "concepts/a.md", extra=rel, body="[[b]]")
    _page(tmp_path, "concepts/b.md", body="[[a]]")
    _write(tmp_path, "_archives/old-thread.md", "# archived\n")

    report = lint_vault(tmp_path, require_trust_ledger=False)

    assert report["findings"]["typed_relationship_issues"] == []


def test_archived_targets_stay_out_of_page_scope(tmp_path: Path) -> None:
    # Resolving a target is not scanning it: no findings about the archived file itself, and a
    # link from it does not rescue a content page from being an orphan.
    _page(tmp_path, "concepts/a.md")
    _write(tmp_path, "_archives/old-thread.md", "no frontmatter [[a]]\n")

    report = lint_vault(tmp_path, require_trust_ledger=False)

    flat = str(report["findings"])
    assert "_archives" not in flat
    assert report["findings"]["orphan_pages"] == ["concepts/a.md"]


# --- vault-root agent instruction files are not pages ------------------------------------------


@pytest.mark.parametrize("name", ["CLAUDE.md", "AGENTS.md"])
def test_root_agent_file_is_not_linted_as_a_page(tmp_path: Path, name: str) -> None:
    _page(tmp_path, "concepts/a.md", body="[[b]]")
    _page(tmp_path, "concepts/b.md", body="[[a]]")
    _write(tmp_path, name, "# Vault instructions\nno frontmatter here\n")

    report = lint_vault(tmp_path, require_trust_ledger=False)

    assert name not in str(report["findings"])


def test_a_nested_claude_md_is_still_a_page(tmp_path: Path) -> None:
    _write(tmp_path, "notes/CLAUDE.md", "# no frontmatter\n")

    report = lint_vault(tmp_path, require_trust_ledger=False)

    assert any(
        item["page"] == "notes/CLAUDE.md"
        for item in report["findings"]["missing_frontmatter"]
    )


def test_root_agent_file_is_not_a_trust_ledger_error(tmp_path: Path) -> None:
    _page(tmp_path, "concepts/a.md")
    _write(tmp_path, "CLAUDE.md", "# Vault instructions\n")
    ledger = build_trust_ledger(tmp_path, reviewed_at="2026-12-01T12:00:00-08:00")
    assert "CLAUDE.md" not in ledger["pages"]
    write_trust_ledger(tmp_path / "_meta" / "trust-ledger.json", ledger, vault=tmp_path)

    report = check_trust_ledger(tmp_path)

    assert report["errors"] == []


# --- empty sources -----------------------------------------------------------------------------


@pytest.mark.parametrize("sources", ["[]", "[ ]", '""', "''", "null", "~", ""])
def test_empty_sources_is_a_warning(tmp_path: Path, sources: str) -> None:
    _page(tmp_path, "concepts/a.md", sources=sources, body="[[b]]")
    _page(tmp_path, "concepts/b.md", body="[[a]]")

    report = lint_vault(tmp_path, require_trust_ledger=False)

    assert report["findings"]["empty_sources"] == ["concepts/a.md"]
    assert report["findings"]["missing_frontmatter"] == []
    assert report["status"] == "warn"


@pytest.mark.parametrize(
    "sources",
    [
        "[manual]",
        '["agent:claude-session x (2026-12-01)"]',
        '\n  - "conversation:2026-12-01"',
        "\n  - a\n  - b",
    ],
)
def test_non_empty_sources_is_not_flagged(tmp_path: Path, sources: str) -> None:
    _page(tmp_path, "concepts/a.md", sources=sources, body="[[b]]")
    _page(tmp_path, "concepts/b.md", body="[[a]]")

    report = lint_vault(tmp_path, require_trust_ledger=False)

    assert report["findings"]["empty_sources"] == []


def test_reserved_pages_are_not_flagged_for_empty_sources(tmp_path: Path) -> None:
    _page(tmp_path, "index.md", sources="[]", body="[[a]]")
    _page(tmp_path, "concepts/a.md", body="[[index]]")

    report = lint_vault(tmp_path, require_trust_ledger=False)

    assert report["findings"]["empty_sources"] == []


def test_empty_sources_as_the_last_frontmatter_key_is_flagged(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "concepts/a.md",
        "---\ntitle: a\ncategory: concepts\ntags: [test]\nsummary: A page.\ncreated: 2026-07-01\n"
        "updated: 2026-07-01\nbase_confidence: 0.8\nlifecycle: draft\nsources:\n---\n# a\n[[b]]\n",
    )
    _page(tmp_path, "concepts/b.md", body="[[a]]")

    report = lint_vault(tmp_path, require_trust_ledger=False)

    assert report["findings"]["empty_sources"] == ["concepts/a.md"]
