"""Fork-local: the frontmatter parse gate's CLI, as the vault pre-commit hook runs it.

The hook copies ``obsidian_wiki/frontmatter_check.py`` alone into a hooks directory and runs it
with ``python3 -I``, so it must work as a standalone file with no package on the path, and its
exit codes are the hook's verdict: 0 commit, 3 block on issues, anything else block as
"could not run". A checker that crashed and exited 0 would pass every commit.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from obsidian_wiki import frontmatter_check
from obsidian_wiki.lint import _frontmatter_issues

SOURCE = Path(frontmatter_check.__file__)

CLEAN = (
    '---\ntitle: A\nsources: ["agent:claude-session a (2026-12-01)", "b"]\n---\n# A\n'
)
# The escaped shape (21a50c8): the second entry lost its opening quote.
DROPPED = (
    '---\ntitle: B\nsources: ["agent:claude-session new (2026-11-21)", '
    'agent:claude-session old, step 2 (2026-11-14)", "c"]\n---\n# B\n'
)


def _standalone(tmp_path: Path) -> Path:
    """Copy the checker where no package can be imported, exactly as the installer does."""
    dest = tmp_path / "hooks" / "frontmatter_check.py"
    dest.parent.mkdir(parents=True)
    shutil.copy(SOURCE, dest)
    return dest


def _run(checker: Path, root: Path, *names: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", str(checker), "--root", str(root), "--", *names],
        capture_output=True,
        text=True,
        cwd=checker.parent,
    )


def test_lint_and_gate_share_one_scanner() -> None:
    assert _frontmatter_issues is frontmatter_check.frontmatter_issues


def test_standalone_clean_page_exits_0(tmp_path: Path) -> None:
    checker = _standalone(tmp_path)
    (tmp_path / "a.md").write_text(CLEAN, encoding="utf-8")
    result = _run(checker, tmp_path, "a.md")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 file(s), 0 issue(s)" in result.stderr


def test_standalone_dropped_quote_exits_3_and_names_the_page(tmp_path: Path) -> None:
    checker = _standalone(tmp_path)
    (tmp_path / "a.md").write_text(CLEAN, encoding="utf-8")
    (tmp_path / "b.md").write_text(DROPPED, encoding="utf-8")
    result = _run(checker, tmp_path, "a.md", "b.md")
    assert result.returncode == 3
    assert result.stdout.strip() == (
        "b.md: sources: stray double quote in an unquoted element (dropped opening quote?)"
    )


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("---\ntitle: A\nsources: [a]\n# never closed\n", "unterminated frontmatter"),
        (b"---\ntitle: \xff\n---\n", "not valid UTF-8"),
        ("﻿" + DROPPED, "stray double quote"),
        (DROPPED.replace("\n", "\r\n"), "stray double quote"),
    ],
)
def test_standalone_flags_broken_page_shapes(
    tmp_path: Path, content, expected: str
) -> None:
    checker = _standalone(tmp_path)
    page = tmp_path / "p.md"
    if isinstance(content, bytes):
        page.write_bytes(content)
    else:
        page.write_bytes(content.encode("utf-8"))
    result = _run(checker, tmp_path, "p.md")
    assert result.returncode == 3
    assert expected in result.stdout


@pytest.mark.parametrize(
    "content",
    [
        "# no frontmatter at all\n",
        "---\n---\n# empty frontmatter\n",
        '---\ntitle: A\nrelationships:\n  - target: "[[x]]"\n    type: uses\n---\n',
    ],
)
def test_standalone_does_not_flag_valid_pages(tmp_path: Path, content: str) -> None:
    checker = _standalone(tmp_path)
    (tmp_path / "p.md").write_text(content, encoding="utf-8")
    assert _run(checker, tmp_path, "p.md").returncode == 0


def test_standalone_unreadable_file_exits_2_not_0(tmp_path: Path) -> None:
    checker = _standalone(tmp_path)
    result = _run(checker, tmp_path, "missing.md")
    assert result.returncode == 2


def test_standalone_bad_usage_exits_2(tmp_path: Path) -> None:
    checker = _standalone(tmp_path)
    result = subprocess.run(
        [sys.executable, "-I", str(checker), "--root"], capture_output=True, text=True
    )
    assert result.returncode == 2


@pytest.mark.parametrize(
    "line",
    [
        "summary: every page at every scale: thesis, plan, code",  # 9db9d1c, rejected by all parsers
        "title: Foo:",
        "summary: see 'x': y",
    ],
)
def test_plain_value_with_colon_space_is_flagged(line: str) -> None:
    issues = frontmatter_check.check_text(f"---\n{line}\n---\n")
    assert [i["issue"] for i in issues] == ["': ' inside an unquoted value (quote the value)"]


@pytest.mark.parametrize(
    "line",
    [
        "source_url: https://example.com/a",
        "created: 2026-11-21T10:00:00-0800",
        "t: 10:30",
        "summary: x #see: y",
        'title: "a: b"',
        "title: 'a: b'",
        "summary: >-\n  folded text: with a colon",
        "tags: [a, b]",
        "aliases:\n  - \"x: y\"",
    ],
)
def test_valid_plain_and_block_values_are_not_flagged(line: str) -> None:
    assert frontmatter_check.check_text(f"---\n{line}\n---\n") == []


def test_no_files_exits_2_not_0(tmp_path: Path) -> None:
    checker = _standalone(tmp_path)
    result = subprocess.run(
        [sys.executable, "-I", str(checker), "--root", str(tmp_path), "--"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2


def test_symlinked_page_is_skipped_not_failed(tmp_path: Path) -> None:
    checker = _standalone(tmp_path)
    (tmp_path / "good.md").write_text(CLEAN, encoding="utf-8")
    (tmp_path / "link.md").symlink_to("good.md")
    result = _run(checker, tmp_path, "link.md")
    assert result.returncode == 0
    assert "skipping symlink link.md" in result.stderr
