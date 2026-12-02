"""Fork-local: the post-sync frontmatter backstop, observed at the consequence.

Three layers, each driven for real: the checker's ``--git-tree`` mode is covered in
test_frontmatter_check.py; here, ``scripts/vault-frontmatter-check`` (state files, unchecked
reasons, notifications, the zsh login lines) and, locally only, the real ``~/bin/vault-sync``
through its test seams (skipped where it is absent, as in CI). Every routing case asserts what the
owner would see: the state file naming the page, or the reason the check could not run.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
VAULT_SYNC = Path(os.environ.get("VAULT_SYNC_UNDER_TEST", str(Path.home() / "bin" / "vault-sync")))

pytestmark = pytest.mark.skipif(
    not all(shutil.which(t) for t in ("bash", "git", "perl")),
    reason="needs bash, git and perl",
)

CLEAN = (
    '---\ntitle: A\nsources: ["agent:claude-session a (2026-12-01)", "b"]\n---\n# A\n'
)
DROPPED = (
    '---\ntitle: B\nsources: ["agent:claude-session new (2026-11-21)", '
    'agent:claude-session old, step 2 (2026-11-14)", "c"]\n---\n# B\n'
)
GIT_ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        env={**os.environ, **GIT_ENV},
        check=check,
    )


def _framework(root: Path) -> Path:
    fw = root / "framework"
    (fw / "scripts").mkdir(parents=True)
    (fw / "obsidian_wiki").mkdir()
    for name in (
        "install-vault-hooks.sh",
        "vault-frontmatter-check",
        "vault-hub-check",
        "frontmatter-login.zsh",
    ):
        shutil.copy(REPO / "scripts" / name, fw / "scripts")
    for name in ("hub_contract.py", "frontmatter_check.py"):
        shutil.copy(REPO / "obsidian_wiki" / name, fw / "obsidian_wiki")
    _git(fw, "init", "-q")
    _git(fw, "add", "-A")
    _git(fw, "commit", "-q", "-m", "fw")
    return fw


def _install(fw: Path, vault: Path, hooks: Path) -> None:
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


def _write(repo: Path, page: str, content: str) -> None:
    path = repo / page
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _commit(
    repo: Path, page: str, content: str, *, verify: bool = False
) -> subprocess.CompletedProcess[str]:
    _write(repo, page, content)
    _git(repo, "add", page)
    args = ["commit", "-q", "-m", f"edit {page}"] + ([] if verify else ["--no-verify"])
    return _git(repo, *args, check=False)


def _repin(hooks: Path, key: str, path: Path) -> None:
    sha = subprocess.run(
        ["shasum", "-a", "256", str(path)], capture_output=True, text=True
    ).stdout.split()[0]
    pinned = hooks / "PINNED"
    lines = [l for l in pinned.read_text().splitlines() if not l.startswith(f"{key}=")]
    pinned.write_text("\n".join(lines + [f"{key}={sha}"]) + "\n")


class Box:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.fw = _framework(root)
        self.vault = root / "vault"
        self.vault.mkdir()
        _git(self.vault, "init", "-q", "-b", "main")
        _commit(self.vault, "a.md", CLEAN)
        self.hooks = root / "hooks"
        self.state = root / "state"
        self.state.mkdir()
        _install(self.fw, self.vault, self.hooks)
        self.stub = root / "stubbin"
        self.stub.mkdir()
        self.notified = root / "osascript.log"
        stub = self.stub / "osascript"
        stub.write_text(
            f'#!/bin/bash\nprintf "%s\\0" "$@" >> "{self.notified}"\necho >> "{self.notified}"\n'
        )
        stub.chmod(0o755)

    def env(self, **extra: str) -> dict[str, str]:
        return {
            **os.environ,
            "PATH": f"{self.stub}:{os.environ['PATH']}",
            "VAULT_HOOKS_DIR": str(self.hooks),
            "VAULT_FM_STATE_DIR": str(self.state),
            "VAULT_SYNC_QUIET": "0",
            **extra,
        }

    def check(self, **extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(self.hooks / "vault-frontmatter-check"), str(self.vault)],
            capture_output=True,
            text=True,
            env=self.env(**extra),
            timeout=60,
        )

    def state_file(self, name: str) -> str | None:
        path = self.state / f".frontmatter-{name}"
        return path.read_text() if path.exists() else None

    def notifications(self) -> list[str]:
        return self.notified.read_text().splitlines() if self.notified.exists() else []


@pytest.fixture()
def box(tmp_path: Path) -> Box:
    return Box(tmp_path)


# --- the script -----------------------------------------------------------------------------


def test_clean_vault_passes_and_writes_the_heartbeat(box: Box) -> None:
    result = box.check()
    assert result.returncode == 0
    assert "pass at" in result.stdout
    heartbeat = box.state_file("last-checked")
    assert heartbeat is not None and heartbeat.split()[2] == "1"
    assert box.state_file("malformed") is None
    assert box.state_file("unchecked") is None


def test_broken_commit_is_named_and_persists_until_a_passing_check(box: Box) -> None:
    _commit(box.vault, "b.md", DROPPED)
    box.check()
    malformed = box.state_file("malformed")
    assert malformed is not None
    assert "b.md: sources: stray double quote" in malformed
    box.check()  # a second run with the page still broken
    assert box.state_file("malformed") is not None
    _commit(box.vault, "b.md", CLEAN)
    box.check()
    assert box.state_file("malformed") is None


def test_it_reads_the_commit_not_the_working_tree(box: Box) -> None:
    _commit(box.vault, "b.md", DROPPED)
    _write(box.vault, "b.md", CLEAN)  # fixed on disk, still broken at HEAD
    box.check()
    assert box.state_file("malformed") is not None


def test_amended_page_is_still_caught(box: Box) -> None:
    _commit(box.vault, "b.md", DROPPED)
    _write(box.vault, "other.md", CLEAN)
    _git(box.vault, "add", "other.md")
    _git(box.vault, "commit", "-q", "--amend", "--no-verify", "-m", "amend")
    box.check()
    assert "b.md:" in (box.state_file("malformed") or "")


def test_notification_fires_on_transition_only_with_fixed_text(box: Box) -> None:
    _commit(box.vault, "b.md", DROPPED)
    box.check()
    assert len(box.notifications()) == 1
    box.check()  # same set: silent
    assert len(box.notifications()) == 1
    _commit(box.vault, "c.md", DROPPED)
    box.check()  # changed set: notify again
    assert len(box.notifications()) == 2
    assert all("b.md" not in n and "c.md" not in n for n in box.notifications())
    _commit(box.vault, "b.md", CLEAN)
    _commit(box.vault, "c.md", CLEAN)
    box.check()
    assert box.state_file("notified") is None


def test_quiet_suppresses_the_notification(box: Box) -> None:
    _commit(box.vault, "b.md", DROPPED)
    box.check(VAULT_SYNC_QUIET="1")
    assert box.notifications() == []
    assert box.state_file("malformed") is not None


def test_page_text_never_reaches_osascript(box: Box) -> None:
    hostile = 'x" & (do shell script "touch PWNED") & ".md'
    _commit(box.vault, hostile, DROPPED)
    box.check()
    assert box.notifications(), "expected one notification"
    assert all(
        "do shell script" not in n and "PWNED" not in n for n in box.notifications()
    )
    assert hostile in (box.state_file("malformed") or "")


@pytest.mark.parametrize(
    ("tamper", "reason"),
    [
        ("checker", "checker-sha256-mismatch"),
        ("hook", "hook-sha256-mismatch"),
        ("unarm", "hook-not-armed"),
        ("python", "checker-exit-"),
        ("drop", "page-count-drop-2-from-1000"),
    ],
)
def test_could_not_run_is_reported_and_keeps_the_malformed_warning(
    box: Box, tamper: str, reason: str
) -> None:
    _commit(box.vault, "b.md", DROPPED)
    box.check()
    assert box.state_file("malformed") is not None
    _commit(box.vault, "b.md", CLEAN)  # fixed, but the next check cannot run
    if tamper == "checker":
        (box.hooks / "frontmatter_check.py").write_text("# tampered\n")
    elif tamper == "hook":
        (box.hooks / "pre-commit").write_text("#!/bin/bash\nexit 0\n")
    elif tamper == "unarm":
        _git(box.vault, "config", "--unset", "core.hooksPath")
    elif tamper == "python":
        pinned = box.hooks / "PINNED"
        pinned.write_text(
            "".join(
                "python=/nonexistent/python3\n" if l.startswith("python=") else l
                for l in pinned.read_text().splitlines(True)
            )
        )
    elif tamper == "drop":
        (box.state / ".frontmatter-last-checked").write_text(
            "2026-12-01T00:00:00 abc 1000\n"
        )
    result = box.check()
    assert result.returncode == 0
    assert reason in (box.state_file("unchecked") or "")
    assert box.state_file("malformed") is not None, (
        "an unchecked run must not clear the warning"
    )


def test_no_head_is_unchecked(tmp_path: Path) -> None:
    b = Box(tmp_path)
    empty = tmp_path / "empty"
    empty.mkdir()
    _git(empty, "init", "-q", "-b", "main")
    _git(empty, "config", "core.hooksPath", str(b.hooks))
    subprocess.run(
        ["bash", str(b.hooks / "vault-frontmatter-check"), str(empty)],
        env=b.env(),
        capture_output=True,
        text=True,
    )
    assert "no-HEAD" in (b.state_file("unchecked") or "")


@pytest.mark.parametrize(
    ("fake", "reason"),
    [
        (
            'echo "frontmatter-check: 7 file(s), 0 issue(s)" >&2; exit 0',
            "page-count-mismatch-7-vs-1",
        ),
        ("exit 0", "no-summary"),
        ('echo "frontmatter-check: 0 file(s), 0 issue(s)" >&2; exit 0', "zero-pages"),
    ],
)
def test_checker_output_that_cannot_be_trusted_is_unchecked(
    box: Box, fake: str, reason: str
) -> None:
    checker = box.hooks / "frontmatter_check.py"
    checker.write_text(f"import os\nos.execvp('bash', ['bash', '-c', {fake!r}])\n")
    _repin(box.hooks, "fm_sha256", checker)
    box.check()
    assert reason in (box.state_file("unchecked") or "")
    assert box.state_file("last-checked") is None


def test_install_stale_is_reported_and_cleared(box: Box) -> None:
    box.check(OBSIDIAN_WIKI_REPO=str(box.fw))
    assert box.state_file("install-stale") is None
    (box.fw / "obsidian_wiki" / "frontmatter_check.py").write_text("# newer\n")
    _git(box.fw, "commit", "-q", "-am", "newer checker")
    box.check(OBSIDIAN_WIKI_REPO=str(box.fw))
    assert box.state_file("install-stale") is not None


# --- the zsh login lines ---------------------------------------------------------------------


def _login(box: Box, prelude: str = "") -> str:
    result = subprocess.run(
        ["zsh", "-f", "-c", f"{prelude}\nsource {box.hooks / 'frontmatter-login.zsh'}"],
        capture_output=True,
        text=True,
        env={**os.environ, "VAULT_FM_STATE_DIR": str(box.state), "TERM": "dumb"},
    )
    return result.stdout + result.stderr


@pytest.mark.skipif(shutil.which("zsh") is None, reason="needs zsh")
def test_zsh_lines_for_each_state(box: Box) -> None:
    assert "no completed check yet" in _login(box)
    box.check()
    assert _login(box).strip() == ""
    _commit(box.vault, "50% done.md", DROPPED)
    box.check()
    out = _login(box)
    assert "malformed" in out and "50% done.md: sources:" in out
    (box.hooks / "frontmatter_check.py").write_text("# tampered\n")
    box.check()
    assert "last check could not run (checker-sha256-mismatch" in _login(box)
    old = time.time() - 3 * 86400
    os.utime(box.state / ".frontmatter-last-checked", (old, old))
    assert "no completed check since" in _login(box)


# --- the real vault-sync (local only) ---------------------------------------------------------

needs_vault_sync = pytest.mark.skipif(
    not VAULT_SYNC.exists() or "VAULT_SYNC_STATE_DIR" not in VAULT_SYNC.read_text(),
    reason="needs ~/bin/vault-sync with test seams (local only)",
)


class Sync:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.origin = root / "origin.git"
        _git(root, "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.writer = root / "writer"
        _git(root, "clone", "-q", str(self.origin), str(self.writer))
        _commit(self.writer, "a.md", CLEAN)
        _git(self.writer, "push", "-q", "origin", "main")
        self.laptop = root / "laptop"
        _git(root, "clone", "-q", str(self.origin), str(self.laptop))
        for repo in (self.writer, self.laptop):
            _git(repo, "config", "user.name", "t")
            _git(repo, "config", "user.email", "t@example.invalid")
        self.fw = _framework(root)
        self.hooks = root / "hooks"
        _install(self.fw, self.laptop, self.hooks)
        self.state = root / "state"
        self.state.mkdir()
        self.config = root / "config"
        self.config.write_text(f'OBSIDIAN_VAULT_PATH="{self.laptop}"\n')
        self.key = root / "key"
        self.key.write_text("dummy\n")

    def run(self, **extra: str) -> subprocess.CompletedProcess[str]:
        env = {
            **os.environ,
            **GIT_ENV,
            "VAULT_SYNC_CONFIG": str(self.config),
            "VAULT_SYNC_KEY": str(self.key),
            "VAULT_SYNC_STATE_DIR": str(self.state),
            "VAULT_HOOKS_DIR": str(self.hooks),
            "VAULT_SYNC_QUIET": "1",
            "VAULT_SYNC_FETCH_ATTEMPTS": "1",
            **extra,
        }
        env.pop("GIT_CONFIG_GLOBAL")
        return subprocess.run(
            ["bash", str(VAULT_SYNC)],
            capture_output=True,
            text=True,
            env=env,
            timeout=120,
        )

    def state_file(self, name: str) -> str | None:
        path = self.state / name
        return path.read_text() if path.exists() else None


@pytest.fixture()
def sync(tmp_path: Path) -> Sync:
    return Sync(tmp_path)


@needs_vault_sync
def test_sync_route_fast_forward_names_the_page_and_still_succeeds(sync: Sync) -> None:
    _commit(sync.writer, "b.md", DROPPED)
    _git(sync.writer, "push", "-q", "origin", "main")
    result = sync.run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "b.md: sources:" in (sync.state_file(".frontmatter-malformed") or "")
    assert sync.run().returncode == 0  # nothing new: still red
    assert sync.state_file(".frontmatter-malformed") is not None
    _commit(sync.writer, "b.md", CLEAN)
    _git(sync.writer, "push", "-q", "origin", "main")
    sync.run()
    assert sync.state_file(".frontmatter-malformed") is None


@needs_vault_sync
def test_sync_route_rebase(sync: Sync) -> None:
    _commit(sync.laptop, "local.md", CLEAN, verify=True)
    _commit(sync.writer, "b.md", DROPPED)
    _git(sync.writer, "push", "-q", "origin", "main")
    result = sync.run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "rebased" in result.stdout
    assert "b.md: sources:" in (sync.state_file(".frontmatter-malformed") or "")


@needs_vault_sync
def test_sync_route_local_no_verify(sync: Sync) -> None:
    _commit(sync.laptop, "b.md", DROPPED)
    assert sync.run().returncode == 0
    assert "b.md: sources:" in (sync.state_file(".frontmatter-malformed") or "")


@needs_vault_sync
def test_check_runs_even_when_the_push_is_rejected(sync: Sync) -> None:
    hook = sync.origin / "hooks" / "pre-receive"
    hook.write_text("#!/bin/bash\nexit 1\n")
    hook.chmod(0o755)
    _commit(sync.laptop, "b.md", DROPPED)
    result = sync.run()
    assert result.returncode == 1
    assert sync.state_file(".vault-sync-failures") == "1\n"
    assert "b.md: sources:" in (sync.state_file(".frontmatter-malformed") or "")


@needs_vault_sync
def test_missing_check_script_is_unchecked_not_skipped(sync: Sync) -> None:
    (sync.hooks / "vault-frontmatter-check").unlink()
    result = sync.run()
    assert result.returncode == 0
    assert "script-missing" in (sync.state_file(".frontmatter-unchecked") or "")
    assert "frontmatter: unchecked (script-missing)" in result.stdout


@needs_vault_sync
def test_unpinned_check_script_is_not_run(sync: Sync) -> None:
    script = sync.hooks / "vault-frontmatter-check"
    script.write_text(script.read_text() + "\n# hand edit\n")
    sync.run()
    assert "script-sha256-mismatch" in (sync.state_file(".frontmatter-unchecked") or "")


@needs_vault_sync
def test_a_hanging_check_times_out_and_the_sync_completes(sync: Sync) -> None:
    script = sync.hooks / "vault-frontmatter-check"
    marker = f"{os.getpid() % 1000}.{int(time.time()) % 1000}"  # a unique sleep length to find orphans
    script.write_text(f"#!/bin/bash\nsleep 3{marker}\n")
    _repin(sync.hooks, "fmcheck_sha256", script)
    started = time.time()
    result = sync.run(VAULT_SYNC_CHECK_TIMEOUT="2")
    assert result.returncode == 0
    assert time.time() - started < 25
    assert "timeout-2s" in (sync.state_file(".frontmatter-unchecked") or "")
    time.sleep(0.5)
    left = subprocess.run(["pgrep", "-f", f"sleep 3{marker}"], capture_output=True, text=True).stdout
    assert left == "", "the whole process group must be killed, not just the check script"


@needs_vault_sync
def test_vault_sync_notify_passes_text_as_data(tmp_path: Path) -> None:
    source = VAULT_SYNC.read_text()
    start = source.index("notify() {")
    func = source[start : source.index("\n}\n", start) + 3]
    log = tmp_path / "args"
    stub = tmp_path / "osascript"
    stub.write_text(f'#!/bin/bash\nprintf "%s\\n" "$@" > "{log}"\n')
    stub.chmod(0o755)
    payload = 'x" & (do shell script "touch PWNED") & "'
    subprocess.run(
        ["bash", "-c", f'QUIET=0\n{func}\nnotify "title" "$1"', "_", payload],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        check=True,
    )
    args = log.read_text().splitlines()
    scripts = [args[i + 1] for i, a in enumerate(args) if a == "-e"]
    assert all("PWNED" not in s for s in scripts), (
        "payload must not be part of the AppleScript source"
    )
    assert payload in args


# --- calibration on real history (opt-in) -----------------------------------------------------


def test_calibration_against_pyyaml_over_vault_history() -> None:
    """Known answer from data outside the pipeline. Set OBSIDIAN_WIKI_CALIBRATION_VAULT to the vault.

    Population: every distinct .md blob (mode 100644/100755) that `git log --raw` shows added or
    modified in a commit reachable from HEAD (merge commits show no diff and add none). Oracle: PyYAML rejects the frontmatter, or loads a list item ending in a stray quote.
    Pass: the checker's flagged set equals the oracle's (no false positives, no false negatives).
    Recorded 2026-12-02 by this harness: 4,192 blobs, 39 flagged, 0 FP, 0 FN. (A per-commit
    diff-tree scan counts 4,194; the floor below is this harness's own count.)
    """
    yaml = pytest.importorskip("yaml")
    root = os.environ.get("OBSIDIAN_WIKI_CALIBRATION_VAULT")
    if not root:
        pytest.skip("OBSIDIAN_WIKI_CALIBRATION_VAULT not set")
    sys.path.insert(0, str(REPO / "obsidian_wiki"))
    import frontmatter_check as fc
    import re

    vault = Path(root)

    def oracle(raw: bytes) -> bool:
        try:
            text = raw.decode("utf-8").replace("\r\n", "\n")
        except UnicodeDecodeError:
            return True
        text = text.lstrip("﻿")
        if not text.startswith("---\n"):
            return False
        close = re.search(r"\n---[ \t]*(?:\n|$)", text[3:])
        if not close:
            return True
        try:
            data = yaml.safe_load(text[4 : 3 + close.start() + 1])
        except yaml.YAMLError:
            return True

        def stray(v) -> bool:
            if isinstance(v, str):
                return v.endswith('"')
            if isinstance(v, list):
                return any(stray(x) for x in v)
            if isinstance(v, dict):
                return any(stray(x) for x in v.values())
            return False

        return isinstance(data, dict) and any(isinstance(v, list) and stray(v) for v in data.values())

    log = subprocess.run(
        ["git", "-C", str(vault), "log", "--format=", "--raw", "-z", "--no-renames", "--no-abbrev", "-r"],
        capture_output=True,
        check=True,
    ).stdout.split(b"\0")
    blobs = {}
    for i in range(0, len(log) - 1):
        meta = log[i].lstrip(b"\n")
        if meta.startswith(b":") and log[i + 1].endswith(b".md"):
            parts = meta[1:].split(b" ")
            if parts[1] in (b"100644", b"100755") and parts[4] != b"D":
                blobs.setdefault(parts[3].decode(), log[i + 1].decode("utf-8", "surrogateescape"))
    assert len(blobs) >= 4192
    batch = subprocess.run(
        ["git", "-C", str(vault), "cat-file", "--batch"],
        input="".join(f"{b}\n" for b in blobs).encode(),
        capture_output=True,
        check=True,
    ).stdout
    pos, fp, fn, flagged = 0, [], [], 0
    for oid, path in blobs.items():
        end = batch.index(b"\n", pos)
        size = int(batch[pos:end].split()[2])
        raw = batch[end + 1 : end + 1 + size]
        pos = end + 2 + size
        ours, theirs = bool(fc.check_bytes(raw)), oracle(raw)
        flagged += ours
        if ours and not theirs:
            fp.append(path)
        elif theirs and not ours:
            fn.append(path)
    assert (fp, fn) == ([], []), (fp[:5], fn[:5])
    assert flagged >= 39

    def tree_issues(rev: str) -> set[str]:
        sha = subprocess.run(["git", "-C", str(vault), "rev-parse", rev], capture_output=True, text=True).stdout.strip()
        result = subprocess.run(
            [sys.executable, "-I", str(REPO / "obsidian_wiki" / "frontmatter_check.py"), "--git-tree", sha, "--repo", str(vault)],
            capture_output=True,
            text=True,
        )
        return {line.split(":", 1)[0] for line in result.stdout.splitlines()}

    assert tree_issues("21a50c8") == {"projects/rubrica/rubrica-engineering.md", "skills/multi-agent-review-pattern.md"}
    assert tree_issues("290d09f") == {"projects/rubrica/rubrica.md"}
    assert tree_issues("bc95ab9") == {"projects/rubrica/rubrica.md"}
    assert tree_issues("HEAD") == set()



@pytest.mark.skipif(shutil.which("zsh") is None, reason="needs zsh")
def test_zsh_lines_never_execute_page_text(box: Box, tmp_path: Path) -> None:
    pwned = tmp_path / "PWNED"
    hostile = f"$(touch {pwned}) `touch {pwned}` %F{{blue}}\x1b[2J.md"
    _commit(box.vault, hostile.replace("\\x1b", "\x1b"), DROPPED)
    box.check()
    assert box.state_file("malformed") is not None
    out = _login(box, "setopt prompt_subst")
    assert not pwned.exists(), "page text was executed at login"
    assert "$(touch" in out and "%F{blue}" in out  # printed as text, not expanded
    assert "?[2J" in out and "\x1b[2J" not in out  # the page's escape byte is neutralised
