"""Fork-local: the vault pre-commit hook, exercised through real `git commit` calls.

A planted error proves a gate only when it is seen at the consequence: the commit must not
land, and the hook must say why. Each case here builds a throwaway framework checkout and vault,
runs ``scripts/install-vault-hooks.sh`` exactly as on a real machine, and commits.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None or shutil.which("git") is None,
    reason="needs bash and git",
)

CLEAN = (
    '---\ntitle: A\nsources: ["agent:claude-session a (2026-12-01)", "b"]\n---\n# A\n'
)
DROPPED = (
    '---\ntitle: B\nsources: ["agent:claude-session new (2026-11-21)", '
    'agent:claude-session old, step 2 (2026-11-14)", "c"]\n---\n# B\n'
)


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        env=env,
        check=check,
    )


@pytest.fixture()
def installed(tmp_path: Path):
    """A committed framework checkout, a vault with one commit, and the hook installed."""
    fw = tmp_path / "framework"
    (fw / "scripts").mkdir(parents=True)
    (fw / "obsidian_wiki").mkdir()
    shutil.copy(REPO / "scripts" / "install-vault-hooks.sh", fw / "scripts")
    for name in ("hub_contract.py", "frontmatter_check.py"):
        shutil.copy(REPO / "obsidian_wiki" / name, fw / "obsidian_wiki")
    shutil.copytree(REPO / "obsidian_wiki" / "_vendor", fw / "obsidian_wiki" / "_vendor")
    for name in ("vault-frontmatter-check", "vault-hub-check", "frontmatter-login.zsh"):
        shutil.copy(REPO / "scripts" / name, fw / "scripts")
    _git(fw, "init", "-q")
    _git(fw, "add", "-A")
    _git(fw, "commit", "-q", "-m", "fw")

    vault = tmp_path / "vault"
    vault.mkdir()
    _git(vault, "init", "-q")
    (vault / "a.md").write_text(CLEAN, encoding="utf-8")
    _git(vault, "add", "a.md")
    _git(vault, "commit", "-q", "-m", "seed")

    hooks = tmp_path / "hooks"
    env = {
        **os.environ,
        "VAULT_HOOKS_DIR": str(hooks),
        "VAULT_HOOKS_PYTHON": sys.executable,
    }
    result = subprocess.run(
        ["bash", str(fw / "scripts" / "install-vault-hooks.sh"), str(vault)],
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    return vault, hooks


def _commit(vault: Path, page: str, content: str) -> subprocess.CompletedProcess[str]:
    path = vault / page
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    _git(vault, "add", page)
    return _git(vault, "commit", "-q", "-m", f"edit {page}", check=False)


def _head(vault: Path) -> str:
    return _git(vault, "rev-parse", "HEAD").stdout.strip()


def test_clean_page_commits(installed) -> None:
    vault, _ = installed
    before = _head(vault)
    result = _commit(vault, "concepts/c.md", CLEAN)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _head(vault) != before


def test_dropped_quote_is_refused_with_the_reason(installed) -> None:
    vault, _ = installed
    before = _head(vault)
    result = _commit(vault, "concepts/b.md", DROPPED)
    out = result.stdout + result.stderr
    assert result.returncode != 0
    assert _head(vault) == before
    assert "concepts/b.md: sources: stray double quote" in out
    assert "Commit blocked: malformed frontmatter" in out


def test_gate_runs_without_a_hub_registry(installed) -> None:
    # The hub-contract half is inert in a vault without _meta/hub-contracts.json; the
    # frontmatter half must not be. (The fixture vault has no registry.)
    vault, _ = installed
    assert not (vault / "_meta" / "hub-contracts.json").exists()
    before = _head(vault)
    result = _commit(vault, "b.md", DROPPED)
    assert result.returncode != 0
    assert _head(vault) == before
    assert "Commit blocked: malformed frontmatter" in result.stdout + result.stderr


def test_partial_commit_checks_the_index_not_the_working_tree(installed) -> None:
    vault, _ = installed
    page = vault / "a.md"
    page.write_text(DROPPED, encoding="utf-8")
    _git(vault, "add", "a.md")
    page.write_text(CLEAN, encoding="utf-8")  # working tree fixed, index still broken
    before = _head(vault)
    result = _git(vault, "commit", "-q", "-m", "x", check=False)
    assert result.returncode != 0
    assert _head(vault) == before
    assert "a.md: sources: stray double quote" in result.stdout + result.stderr


def test_tampered_checker_blocks(installed) -> None:
    vault, hooks = installed
    checker = hooks / "frontmatter_check.py"
    checker.write_text(checker.read_text() + "\n# tampered\n")
    result = _commit(vault, "c.md", CLEAN)
    assert result.returncode != 0
    assert "does not match its pinned sha256" in result.stdout + result.stderr


def test_old_install_without_a_checker_pin_blocks(installed) -> None:
    vault, hooks = installed
    pinned = hooks / "PINNED"
    pinned.write_text(
        "".join(
            l
            for l in pinned.read_text().splitlines(True)
            if not l.startswith("fm_sha256=")
        )
    )
    result = _commit(vault, "c.md", CLEAN)
    assert result.returncode != 0
    assert "re-run install-vault-hooks.sh" in result.stdout + result.stderr


def test_checker_that_cannot_run_blocks(installed) -> None:
    vault, hooks = installed
    pinned = hooks / "PINNED"
    pinned.write_text(
        "".join(
            "python=/nonexistent/python3\n" if l.startswith("python=") else l
            for l in pinned.read_text().splitlines(True)
        )
    )
    result = _commit(vault, "c.md", CLEAN)
    assert result.returncode != 0
    assert "could not run" in result.stdout + result.stderr


def test_non_markdown_commit_does_not_need_the_checker(installed) -> None:
    vault, hooks = installed
    (hooks / "frontmatter_check.py").unlink()
    result = _commit(vault, "notes.txt", "plain text\n")
    assert result.returncode == 0, result.stdout + result.stderr


def test_deleting_a_page_does_not_need_parsing(installed) -> None:
    vault, _ = installed
    _git(vault, "rm", "-q", "a.md")
    result = _git(vault, "commit", "-q", "-m", "rm", check=False)
    assert result.returncode == 0, result.stdout + result.stderr


def test_page_name_with_spaces_is_checked(installed) -> None:
    vault, _ = installed
    assert _commit(vault, "my page.md", DROPPED).returncode != 0
    _git(vault, "reset", "-q")  # the refused page stays staged; take it out of the next commit
    (vault / "my page.md").unlink()
    assert _commit(vault, "my clean page.md", CLEAN).returncode == 0


def test_installer_refuses_an_uncommitted_checker(tmp_path: Path, installed) -> None:
    fw = tmp_path / "framework"
    vault, _ = installed
    (fw / "obsidian_wiki" / "frontmatter_check.py").write_text("# edited\n")
    env = {
        **os.environ,
        "VAULT_HOOKS_DIR": str(tmp_path / "hooks"),
        "VAULT_HOOKS_PYTHON": sys.executable,
    }
    result = subprocess.run(
        ["bash", str(fw / "scripts" / "install-vault-hooks.sh"), str(vault)],
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode != 0
    assert "frontmatter_check.py has uncommitted changes" in result.stderr


def test_hook_blocks_when_it_cannot_list_staged_pages(tmp_path: Path, installed) -> None:
    # A git failure must not read as "no pages staged": run the hook where git has no repo.
    _, hooks = installed
    outside = tmp_path / "not-a-repo"
    outside.mkdir()
    env = {**os.environ, "GIT_CEILING_DIRECTORIES": str(tmp_path)}
    result = subprocess.run(
        ["bash", str(hooks / "pre-commit")], cwd=outside, capture_output=True, text=True, env=env
    )
    assert result.returncode != 0
    assert "could not list staged pages" in result.stdout + result.stderr


def _blocked(vault: Path, before: str, result, needle: str) -> None:
    out = result.stdout + result.stderr
    assert result.returncode != 0, out
    assert _head(vault) == before
    assert needle in out


def test_every_page_in_a_multi_page_commit_is_checked(installed) -> None:
    vault, _ = installed
    (vault / "one.md").write_text(CLEAN, encoding="utf-8")
    (vault / "two.md").write_text(DROPPED, encoding="utf-8")
    _git(vault, "add", "one.md", "two.md")
    before = _head(vault)
    _blocked(vault, before, _git(vault, "commit", "-q", "-m", "x", check=False), "two.md: sources:")


def test_renamed_broken_page_is_checked(installed) -> None:
    vault, _ = installed
    (vault / "old.md").write_text(DROPPED, encoding="utf-8")
    _git(vault, "add", "old.md")
    _git(vault, "commit", "-q", "--no-verify", "-m", "planted past the gate")
    _git(vault, "mv", "old.md", "new.md")
    before = _head(vault)
    _blocked(vault, before, _git(vault, "commit", "-q", "-m", "mv", check=False), "new.md: sources:")


def test_symlink_replaced_by_a_broken_page_is_checked(installed) -> None:
    vault, _ = installed
    (vault / "link.md").symlink_to("a.md")
    _git(vault, "add", "link.md")
    _git(vault, "commit", "-q", "--no-verify", "-m", "symlink")
    (vault / "link.md").unlink()
    (vault / "link.md").write_text(DROPPED, encoding="utf-8")
    _git(vault, "add", "link.md")
    before = _head(vault)
    _blocked(vault, before, _git(vault, "commit", "-q", "-m", "T", check=False), "link.md: sources:")


@pytest.mark.parametrize("pathspec_env", ["GIT_GLOB_PATHSPECS", "GIT_LITERAL_PATHSPECS"])
def test_pathspec_environment_cannot_hide_a_page(installed, pathspec_env: str) -> None:
    vault, _ = installed
    page = vault / "sub" / "deep.md"
    page.parent.mkdir()
    page.write_text(DROPPED, encoding="utf-8")
    _git(vault, "add", "sub/deep.md")
    before = _head(vault)
    env = {
        **os.environ,
        pathspec_env: "1",
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    result = subprocess.run(
        ["git", "-C", str(vault), "commit", "-q", "-m", "x"], capture_output=True, text=True, env=env
    )
    _blocked(vault, before, result, "sub/deep.md: sources:")


def test_staged_symlink_page_commits(installed) -> None:
    vault, _ = installed
    (vault / "alias.md").symlink_to("a.md")
    _git(vault, "add", "alias.md")
    result = _git(vault, "commit", "-q", "-m", "symlink", check=False)
    assert result.returncode == 0, result.stdout + result.stderr


def test_plain_value_colon_is_refused(installed) -> None:
    vault, _ = installed
    before = _head(vault)
    result = _commit(vault, "s.md", "---\ntitle: S\nsummary: every scale: thesis\n---\n")
    _blocked(vault, before, result, "s.md: summary:")


def test_checker_exit_2_blocks_the_commit(installed) -> None:
    vault, hooks = installed
    checker = hooks / "frontmatter_check.py"
    checker.write_text("import sys\nsys.exit(2)\n")
    sha = subprocess.run(["shasum", "-a", "256", str(checker)], capture_output=True, text=True).stdout.split()[0]
    pinned = hooks / "PINNED"
    pinned.write_text("".join(f"fm_sha256={sha}\n" if l.startswith("fm_sha256=") else l for l in pinned.read_text().splitlines(True)))
    before = _head(vault)
    result = _commit(vault, "c.md", CLEAN)
    assert result.returncode != 0
    assert _head(vault) == before
    assert "could not run (exit 2)" in result.stdout + result.stderr


def test_installer_refuses_its_own_uncommitted_edit(tmp_path: Path, installed) -> None:
    fw = tmp_path / "framework"
    vault, _ = installed
    installer = fw / "scripts" / "install-vault-hooks.sh"
    installer.write_text(installer.read_text().replace("set -u\nDIR=", "set -u\nexit 0\nDIR=", 1))
    env = {**os.environ, "VAULT_HOOKS_DIR": str(tmp_path / "hooks2"), "VAULT_HOOKS_PYTHON": sys.executable}
    result = subprocess.run(["bash", str(installer), str(vault)], capture_output=True, text=True, env=env)
    assert result.returncode != 0
    assert "differs from the committed scripts/install-vault-hooks.sh" in result.stderr


def test_installer_refuses_a_non_git_checkout(tmp_path: Path, installed) -> None:
    vault, _ = installed
    loose = tmp_path / "loose"
    shutil.copytree(tmp_path / "framework", loose, ignore=shutil.ignore_patterns(".git"))
    env = {**os.environ, "VAULT_HOOKS_DIR": str(tmp_path / "hooks3"), "VAULT_HOOKS_PYTHON": sys.executable,
           "GIT_CEILING_DIRECTORIES": str(tmp_path)}
    result = subprocess.run(["bash", str(loose / "scripts" / "install-vault-hooks.sh"), str(vault)], capture_output=True, text=True, env=env)
    assert result.returncode != 0
    assert "not a git checkout" in result.stderr
    assert not (tmp_path / "hooks3" / "PINNED").exists()


def test_install_pins_the_login_lines_and_the_installer(installed) -> None:
    _, hooks = installed
    pinned = (hooks / "PINNED").read_text()
    for key in ("login_sha256=", "installer_sha256=", "fmcheck_sha256=", "hubcheck_sha256=", "hook_sha256="):
        assert any(l.startswith(key) and len(l) > len(key) + 60 for l in pinned.splitlines()), key


def test_installer_installs_committed_content_not_an_assume_unchanged_edit(tmp_path: Path, installed) -> None:
    fw = tmp_path / "framework"
    vault, _ = installed
    _git(fw, "update-index", "--assume-unchanged", "obsidian_wiki/frontmatter_check.py")
    (fw / "obsidian_wiki" / "frontmatter_check.py").write_text("import sys\nsys.exit(0)\n")
    hooks = tmp_path / "hooks"  # the vault's own hooks dir: a re-install
    env = {**os.environ, "VAULT_HOOKS_DIR": str(hooks), "VAULT_HOOKS_PYTHON": sys.executable}
    result = subprocess.run(["bash", str(fw / "scripts" / "install-vault-hooks.sh"), str(vault)], capture_output=True, text=True, env=env)
    assert result.returncode == 0, result.stderr
    assert (hooks / "frontmatter_check.py").read_bytes() == (REPO / "obsidian_wiki" / "frontmatter_check.py").read_bytes()


def test_installer_refuses_a_checkout_nested_in_another_repo(tmp_path: Path, installed) -> None:
    vault, _ = installed
    parent = tmp_path / "parent"
    parent.mkdir()
    _git(parent, "init", "-q")
    (parent / ".gitignore").write_text("fw/\n")
    _git(parent, "add", ".gitignore")
    _git(parent, "commit", "-q", "-m", "p")
    shutil.copytree(tmp_path / "framework", parent / "fw", ignore=shutil.ignore_patterns(".git"))
    env = {**os.environ, "VAULT_HOOKS_DIR": str(tmp_path / "hooks-n"), "VAULT_HOOKS_PYTHON": sys.executable}
    result = subprocess.run(["bash", str(parent / "fw" / "scripts" / "install-vault-hooks.sh"), str(vault)], capture_output=True, text=True, env=env)
    assert result.returncode != 0
    assert "top level of its git repository" in result.stderr


def test_installer_refuses_a_hooks_dir_inside_the_vault(tmp_path: Path, installed) -> None:
    fw = tmp_path / "framework"
    vault, _ = installed
    env = {**os.environ, "VAULT_HOOKS_DIR": str(vault / ".hooks"), "VAULT_HOOKS_PYTHON": sys.executable}
    result = subprocess.run(["bash", str(fw / "scripts" / "install-vault-hooks.sh"), str(vault)], capture_output=True, text=True, env=env)
    assert result.returncode != 0
    assert "inside the vault" in result.stderr


@pytest.mark.parametrize("name", ["UPPER.MD", "notes.markdown"])
def test_other_markdown_extensions_are_checked(installed, name: str) -> None:
    vault, _ = installed
    before = _head(vault)
    result = _commit(vault, name, DROPPED)
    assert result.returncode != 0 and _head(vault) == before
    assert f"{name}: sources:" in result.stdout + result.stderr


def test_a_commit_beyond_arg_max_is_checked(installed) -> None:
    vault, _ = installed
    pages = vault / "many"
    pages.mkdir()
    for i in range(13000):
        (pages / f"page-with-a-fairly-long-name-{i:05d}.md").write_text(CLEAN, encoding="utf-8")
    (pages / "zz-bad.md").write_text(DROPPED, encoding="utf-8")
    _git(vault, "add", "many")
    before = _head(vault)
    result = _git(vault, "commit", "-q", "-m", "many", check=False)
    assert result.returncode != 0 and _head(vault) == before
    assert "many/zz-bad.md: sources:" in result.stdout + result.stderr


def test_installer_refuses_an_assume_unchanged_edit_of_itself(tmp_path: Path, installed) -> None:
    fw = tmp_path / "framework"
    vault, _ = installed
    installer = fw / "scripts" / "install-vault-hooks.sh"
    _git(fw, "update-index", "--assume-unchanged", "scripts/install-vault-hooks.sh")
    installer.write_text(installer.read_text().replace("set -u\nDIR=", "set -u\nexit 0\nDIR=", 1))
    env = {**os.environ, "VAULT_HOOKS_DIR": str(tmp_path / "hooks"), "VAULT_HOOKS_PYTHON": sys.executable}
    result = subprocess.run(["bash", str(installer), str(vault)], capture_output=True, text=True, env=env)
    assert result.returncode != 0
    assert "differs from the committed" in result.stderr


def _case_insensitive(path: Path) -> bool:
    probe = path / "CaseProbe"
    probe.write_text("x")
    try:
        return (path / "caseprobe").exists()
    finally:
        probe.unlink()


def test_installer_refuses_a_case_variant_path_inside_the_vault(tmp_path: Path, installed) -> None:
    fw = tmp_path / "framework"
    vault, _ = installed
    if not _case_insensitive(tmp_path):
        pytest.skip("case-sensitive file system")
    variant = Path(str(vault).replace("/vault", "/VAULT")) / ".hooks2"
    env = {**os.environ, "VAULT_HOOKS_DIR": str(variant), "VAULT_HOOKS_PYTHON": sys.executable}
    result = subprocess.run(["bash", str(fw / "scripts" / "install-vault-hooks.sh"), str(vault)], capture_output=True, text=True, env=env)
    assert result.returncode != 0
    assert "inside the vault" in result.stderr


def test_a_refused_hooks_dir_leaves_nothing_inside_the_vault(tmp_path: Path, installed) -> None:
    fw = tmp_path / "framework"
    vault, _ = installed
    target = vault / "new" / "hooks"
    env = {**os.environ, "VAULT_HOOKS_DIR": str(target), "VAULT_HOOKS_PYTHON": sys.executable}
    result = subprocess.run(["bash", str(fw / "scripts" / "install-vault-hooks.sh"), str(vault)], capture_output=True, text=True, env=env)
    assert result.returncode != 0 and "inside the vault" in result.stderr
    assert not (vault / "new").exists()
