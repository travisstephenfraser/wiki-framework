"""Fork-local: the frontmatter parse gate's CLI, as the vault pre-commit hook runs it.

The hook copies ``obsidian_wiki/frontmatter_check.py`` alone into a hooks directory and runs it
with ``python3 -I``, so it must work as a standalone file with no package on the path, and its
exit codes are the hook's verdict: 0 commit, 3 block on issues, anything else block as
"could not run". A checker that crashed and exited 0 would pass every commit.
"""

from __future__ import annotations

import os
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


# --- --git-tree: the backstop's view of a commit ----------------------------------------------

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}


def _g(repo: Path, *args: str, stdin: bytes | None = None) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], input=stdin, capture_output=True, check=True, env={**os.environ, **_GIT_ENV}
    ).stdout.decode()


def _repo(tmp_path: Path, files: dict) -> Path:
    repo = tmp_path / "r"
    repo.mkdir()
    _g(repo, "init", "-q")
    for name, content in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode())
    _g(repo, "add", "-A")
    _g(repo, "commit", "-q", "--no-verify", "-m", "x")
    return repo


def _tree(repo: Path, rev: str = "HEAD") -> subprocess.CompletedProcess[str]:
    sha = _g(repo, "rev-parse", rev).strip()
    return subprocess.run(
        [sys.executable, "-I", str(SOURCE), "--git-tree", sha, "--repo", str(repo)], capture_output=True, text=True
    )


def test_git_tree_reads_the_commit_not_the_working_tree(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"a.md": CLEAN, "b.md": DROPPED})
    (repo / "b.md").write_text(CLEAN)  # fixed on disk only
    result = _tree(repo)
    assert result.returncode == 3 and "b.md: sources:" in result.stdout
    assert "2 file(s), 1 issue(s)" in result.stderr


def test_git_tree_clean_commit_with_a_broken_working_tree_passes(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"a.md": CLEAN})
    (repo / "a.md").write_text(DROPPED)
    assert _tree(repo).returncode == 0


def test_git_tree_checks_every_page_and_mode_and_skips_links(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"a.md": CLEAN, "z/last.md": DROPPED, "exec.md": DROPPED, "notes.txt": DROPPED})
    (repo / "exec.md").chmod(0o755)
    (repo / "link.md").symlink_to("a.md")
    _g(repo, "add", "-A")
    blob = _g(repo, "rev-parse", "HEAD").strip()
    _g(repo, "update-index", "--add", "--cacheinfo", f"160000,{blob},sub.md")  # a submodule gitlink
    _g(repo, "commit", "-q", "--no-verify", "-m", "modes")
    result = _tree(repo)
    assert "z/last.md: sources:" in result.stdout and "exec.md: sources:" in result.stdout
    assert "notes.txt" not in result.stdout and "link.md" not in result.stdout and "sub.md" not in result.stdout
    assert "3 file(s), 2 issue(s)" in result.stderr


def test_git_tree_shares_the_hook_decode_path(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"crlf.md": DROPPED.replace("\n", "\r\n"), "bad.md": b"---\ntitle: \xff\n---\n"})
    result = _tree(repo)
    assert "crlf.md: sources: stray double quote" in result.stdout
    assert "bad.md: not valid UTF-8" in result.stdout


def test_git_tree_escapes_a_newline_in_a_path(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"new\nline.md": DROPPED})
    out = _tree(repo).stdout.splitlines()
    assert out == ["new\\nline.md: sources: stray double quote in an unquoted element (dropped opening quote?)"]


def test_git_tree_ignores_replace_refs(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"b.md": DROPPED})
    bad = _g(repo, "rev-parse", "HEAD:b.md").strip()
    good = _g(repo, "hash-object", "-w", "--stdin", stdin=CLEAN.encode()).strip()
    _g(repo, "replace", bad, good)
    assert _tree(repo).returncode == 3


def test_git_tree_large_tree_does_not_deadlock(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"seed.md": CLEAN})
    blob = _g(repo, "rev-parse", "HEAD:seed.md").strip()
    lines = "".join(f"100644 {blob}\tp/{i:05d}-a-fairly-long-page-name.md\n" for i in range(6000))
    _g(repo, "update-index", "--index-info", stdin=lines.encode())
    _g(repo, "commit", "-q", "--no-verify", "-m", "big")
    started = __import__("time").time()
    result = _tree(repo)
    assert result.returncode == 0, result.stderr
    assert "6001 file(s), 0 issue(s)" in result.stderr
    assert __import__("time").time() - started < 20


@pytest.mark.parametrize("files", [{"notes.txt": "x"}])
def test_git_tree_with_no_pages_is_not_a_pass(tmp_path: Path, files: dict) -> None:
    assert _tree(_repo(tmp_path, files)).returncode == 2


def test_git_tree_bad_revision_is_not_a_pass(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"a.md": CLEAN})
    result = subprocess.run(
        [sys.executable, "-I", str(SOURCE), "--git-tree", "0" * 40, "--repo", str(repo)], capture_output=True, text=True
    )
    assert result.returncode == 2


def test_git_tree_refuses_to_pass_when_the_scanner_flags_nothing(tmp_path: Path, monkeypatch) -> None:
    repo = _repo(tmp_path, {"a.md": CLEAN})
    monkeypatch.setattr(frontmatter_check, "check_text", lambda text: [])
    assert frontmatter_check.git_tree(_g(repo, "rev-parse", "HEAD").strip(), str(repo)) == 2
