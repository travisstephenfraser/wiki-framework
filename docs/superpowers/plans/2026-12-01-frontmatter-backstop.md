# Frontmatter backstop: check the committed vault after every sync (v2)

Status: **spec v2, revised after independent review (2026-12-02); awaiting go for Phase 1.**
Nothing below is built. v1 → v2 changes are listed at the end with the finding behind each.

## Problem

The vault pre-commit hook (`1e12fa7`) refuses a commit whose staged pages have broken frontmatter.
It runs only where it is installed and only on commits made there. Three routes put pages on the
laptop's `main` without meeting it:

1. **Commits from another clone**, integrated by `vault-sync`'s fast-forward or rebase (neither
   runs pre-commit). The private `wiki-remote` service commits Slack/voice captures on its own clone
   on the devbox; the devbox's own sessions still run the old hub-only hook until it is reinstalled.
2. **`git commit --no-verify`** on the laptop.
3. **`git commit --amend`** of a page that went in with `--no-verify` (the hook re-reads only the
   index-vs-HEAD diff).

## Goal and non-goals

- **Goal:** within one sync of a broken page landing on `main` by any route, a red zsh line at login
  names a page and its reason, and it stays until the page is fixed.
- **Non-goals:** blocking or failing a sync (detection only; integration and push never depend on
  it), and auto-repair.

## Design

### What runs and when

A read-only script, `vault-frontmatter-check <vault>`, called from **`vault-sync`'s EXIT trap**,
while the sync lock is still held:

- On success that is after integrate and push. On every `fail()` path it still runs, which covers
  the case v1 missed: a push rejected after the ff/rebase already put origin's commits on local
  `main` (vault-sync:150-151 exits before any later step).
- The trap saves `$?`, runs the check, removes the lock, and exits with the saved status. The check
  **never changes vault-sync's exit code or failure counter**.
- **Hard timeout, 60 s**, around the whole check (`perl -e 'alarm 60; exec @ARGV'`; macOS has no
  `timeout`, perl is on both machines). A timeout is reported as "could not run". Without it a hang
  would hold the launchd job, and launchd starts no new scheduled run while one is alive (the
  30-minute stale-lock branch is only reached by a manual run). Logout or reboot clears a hang.

The same trap also calls the existing hub check, and both calls stop failing open: if either script
is missing, not executable or fails its pin, vault-sync writes that check's `unchecked` state with
the reason instead of skipping silently (today vault-sync:159 skips with no trace).

### What it checks

The **whole committed tree** of one resolved sha, every run: every `.md` blob with mode 100644 or
100755, in every directory (`_raw/` and `_archives/` included, matching the hook). Symlinks (120000)
and submodules (160000) are skipped. Full tree, not a `last-checked..HEAD` range: it catches all three
routes the same way, keeps no range state to orphan, and costs about 0.07 s for 355 pages (measured
by two arms under `env -i`).

### Mechanism: `--git-tree SHA --repo DIR` in the pinned checker

Added to `obsidian_wiki/frontmatter_check.py` (still standalone, stdlib only):

- The script resolves `HEAD` to a sha **once** and passes the sha; state is labelled with that sha.
- `git --no-replace-objects ls-tree -r -z --full-tree SHA`, then one `git --no-replace-objects
  cat-file --batch` fed **by oid** (never `REV:path`) through a single `communicate()` with a
  timeout. Write-everything-then-read deadlocks past ~131-152 KB of requests and `--buffer` does
  not help (reproduced twice); `communicate()` handled 2.6 MB.
- Both paths share one `check_bytes(name, raw)`: strict UTF-8 (invalid is an issue), CRLF → LF,
  BOM handled in `check_text`. The hook path and the backstop path cannot drift.
- Run under `env -i` (an inherited `GIT_DIR` made a prototype read another repo).
- Output names are escaped (a newline in a path must not split a line); the count comes from the
  checker's summary, never from counting output lines.
- **Self-checks before any pass is trusted:** a built-in known-bad text must produce an issue; `N`
  (blobs actually read) must equal the script's own count of `.md` blobs in `ls-tree` (computed in
  shell, outside the checker's filter); `N = 0`, or `N` below half the last completed run's `N`, is
  exit 2. Exit codes: 0 clean, 3 issues, 2 could not run.

### Script: `vault-frontmatter-check`

```
vault-frontmatter-check <vault>        DIR=${VAULT_HOOKS_DIR:-~/.config/vault-hooks}
                                       STATE=${VAULT_FM_STATE_DIR:-~/bin}
  pin checks (PINNED): fm_sha256 (checker), fmcheck_sha256 (this script, verified by vault-sync
    before it runs it), hook_sha256 (pre-commit)               -> else unchecked "<which>-sha256-mismatch"
  hook armed: core.hooksPath == DIR and pre-commit executable  -> else unchecked "hook-not-armed"
  sha=$(git rev-parse --verify HEAD)                           -> else unchecked "no-HEAD"
  run checker --git-tree "$sha" --repo <vault> (env -i, under the 60 s alarm)
    0 -> remove .frontmatter-malformed .frontmatter-unchecked .frontmatter-notified;
         write .frontmatter-last-checked "<stamp> <sha> <N>";  echo "pass at <sha7> (<N> pages)"
    3 -> remove .frontmatter-unchecked; write .frontmatter-malformed (first line "<sha7> <count>",
         then every issue, escaped); write .frontmatter-last-checked; notify on transition (below);
         echo "malformed at <sha7>: <count>"
    * -> write .frontmatter-unchecked "<reason> <stamp>" (malformed and last-checked untouched)
  every state write is temp-file + mv; always exit 0
```

**Clearing rule:** `.frontmatter-malformed` is removed **only by a passing check** (exit 0). A
successful sync, an unrelated check or an unchecked run never clears it. (v1's table said "cleared by
the next successful vault-sync"; `ok()` runs after the check, so that would have wiped the warning
seconds after writing it.)

**Notification on transition:** after exit 3, hash the full sorted issue list; if it differs from
`.frontmatter-notified`, notify and store the hash. Repeat runs with the same set are silent; a
changed set notifies again; a pass removes the hash. The notification text is **fixed**:
`frontmatter: <N> malformed page(s), see ~/bin/.frontmatter-malformed`. **No page text ever reaches
osascript**: page paths come from remote writers, and vault-sync's `notify()` passes its message to
`osascript -e "..."` unescaped (an injected `do shell script` ran on a copy). `notify()` itself is
hardened in the same change to pass title and message as `on run argv` arguments, which also closes
the latent case of git stderr reaching it. `VAULT_SYNC_QUIET=1` suppresses it.

### State files (`~/bin`, next to the hub check's; add `.frontmatter-*` to `~/bin/.gitignore`)

| File | Content | Written | Cleared |
|---|---|---|---|
| `.frontmatter-malformed` | `<sha7> <count>`, then every issue | exit 3 | exit 0 only |
| `.frontmatter-unchecked` | `<reason> <stamp>` | could not run | any completed check (0 or 3) |
| `.frontmatter-last-checked` | `<stamp> <sha> <N>` | exit 0 and exit 3 | overwritten only |
| `.frontmatter-notified` | hash of the notified issue set | on notify | exit 0 |

### Surfacing in `~/.zshrc` (state dir overridable, so tests and the live plant can see the lines)

```zsh
__fm=${VAULT_FM_STATE_DIR:-~/bin}
if [[ -s $__fm/.frontmatter-malformed ]]; then
  print -P "%F{red}frontmatter: ${$(head -1 $__fm/.frontmatter-malformed)//\%/%%} malformed; first: ${$(sed -n 2p $__fm/.frontmatter-malformed)//\%/%%}%f"
fi
[[ -s $__fm/.frontmatter-unchecked ]] && print -P "%F{yellow}frontmatter: last check could not run (${$(<$__fm/.frontmatter-unchecked)//\%/%%})%f"
if [[ ! -e $__fm/.frontmatter-last-checked ]]; then
  print -P "%F{yellow}frontmatter: no completed check yet%f"
elif [[ -n $(find $__fm/.frontmatter-last-checked -mmin +2880 2>/dev/null) ]]; then
  print -P "%F{yellow}frontmatter: no completed check since $(cut -d' ' -f1 $__fm/.frontmatter-last-checked)%f"
fi
unset __fm
```

A missing heartbeat is itself a line (v1's `find` printed nothing for a file that never existed, so a
never-installed backstop was silent). `%` is escaped because of `print -P`.

### Where the code lives and how it stays current (Decision 2, refined)

- `scripts/vault-frontmatter-check` and `scripts/vault-hub-check` are versioned in the framework.
  `install-vault-hooks.sh` copies both into the hooks dir (`~/.config/vault-hooks/`, not `~/bin`),
  **always overwriting**, and pins `fmcheck_sha256`, `hubcheck_sha256` and `hook_sha256` in PINNED
  next to the two checker shas. Its uncommitted-changes refusal covers the two scripts too.
  `vault-sync` runs them from the hooks dir and verifies each script's sha before running it.
- The move of `vault-hub-check` is byte-identical first (asserted against `~/bin` HEAD `180e1a2`),
  then any change is a separate commit. `~/bin/vault-hub-check` is removed after the first passing
  run from the hooks dir.
- Optional stale-install line: if PINNED's `fm_sha256` differs from the framework's committed
  `frontmatter_check.py` (path from `OBSIDIAN_WIKI_REPO`), print a yellow "installer not re-run"
  line. A comparison only; nothing runs from the framework checkout.
- `~/bin` is a local git repo with no remote. Commit the pending `vault-sync` wording diff first,
  then the trap change as its own commit (`git revert` is the rollback). `bash -n` plus a manual
  `VAULT_SYNC_QUIET=1 vault-sync` before the next launchd run.

### Known and kept

- A malformed page left **uncommitted** makes the pre-commit block vault-sync's auto-commit, so the
  sync stops until it is fixed. Kept: it is loud (failure counter, notification, 48 h line) and
  loses nothing. The EXIT-trap check still reports anything broken already on `main`.
- `vault-hub-check` reads the working tree while this check reads git; after a successful sync the
  two agree (clean tree). Its header saying "committed tree" is corrected in the move.

## Verification (each observed at the consequence, with its reason)

`tests/test_vault_backstop.py`: throwaway bare origin, two clones, hooks dir and state dir, and a
local-only test (skipped when `~/bin/vault-sync` is absent, as in CI) that runs the real
`~/bin/vault-sync` through new env seams (`VAULT_SYNC_CONFIG`, `VAULT_SYNC_KEY`, `VAULT_SYNC_STATE_DIR`).

1. Route 1, ff: a `--no-verify` page from clone A; clone B syncs; exit 0, push happened,
   `.frontmatter-malformed` names the page and reason. Route 1, rebase (diverged). Route 2: a local
   `--no-verify` commit. Route 3: a broken commit, then `--amend` touching another file.
2. Persistence: two more syncs with the page still broken; the file is still there (kills v1's
   clearing rule). A fix commit clears it.
3. Push rejected after integration: the check still runs and flags the integrated page.
4. Could not run, each with its reason and vault-sync exit 0: script missing (both checks),
   script/checker/hook pin mismatch, hook not armed, python missing, a stub that hangs (timeout),
   self-test failure, `N` mismatch, `N` drop, `N = 0`.
5. Notification: first malformed (one notify), repeat (silent), changed set (notify), fixed (hash
   cleared); a page named with `" & (do shell script ...)` produces only the fixed text, and the
   hardened `notify()` passes the payload as data; `VAULT_SYNC_QUIET` honoured.
6. zsh lines under `zsh -f` with `VAULT_FM_STATE_DIR` set: each state prints its line, including
   "no completed check yet", and nothing when clean.
7. Mechanism: >5,000 entries with no hang; working tree fixed but HEAD broken is red, and the reverse
   is green; a replace ref cannot hide a page; CRLF, non-UTF-8, 100755, a multi-page tree with the
   bad page last, symlink and submodule skipped, a newline in a path.
8. Calibration, committed as an opt-in test: over every `.md` blob reachable from HEAD (4,194 today,
   asserted ≥), flagged = PyYAML-oracle positives (39 today), false positives 0, false negatives 0;
   21a50c8 flags exactly rubrica-engineering and multi-agent-review-pattern; 290d09f and bc95ab9 flag
   rubrica.md; HEAD flags nothing.
9. A mutation pass with the mutant list written down (the five the review named first: drop CRLF
   normalisation, `errors="replace"`, first entry only, 100644 only, no heartbeat write).

Live: on a scratch clone of the real vault with a local bare origin and a scratch state dir, plant a
`--no-verify` page, run the real vault-sync through the seams, and see the red line in
`VAULT_FM_STATE_DIR=<scratch> zsh -i -c exit` plus one notification; fix it and see the line clear.
Then confirm the first real launchd run writes the heartbeat.

## Rollout order (laptop)

0. Independent of all this, now: reinstall the devbox hook (the only thing that checks devbox-made
   commits).
1. Commit the pending `~/bin/vault-sync` diff.
2. Framework commit (checker mode, both scripts, installer, tests, CI fork-guard step); CI green.
3. Run the installer.
4. `~/bin/vault-sync` trap change + hardened `notify()`; `bash -n`; manual quiet run.
5. `.zshrc` lines; open a new shell (expect "no completed check yet" until step 4's run, then none).
6. Live plant. 7. Calibration. 8. `_meta/machine-parity.md` (laptop section and the stale pin line,
   which still says `4dd0e59`), vault `log.md`, memory trap-patch list.

**Rollback:** revert the `~/bin` trap commit, remove the `.zshrc` block, delete `~/bin/.frontmatter-*`
(otherwise a stale red line stays forever), and re-run the installer from the previous framework
commit.

## Phases

1. **Laptop backstop** (above).
2. **Devbox parity.** Same installer; `vault-pull` calls the check from its EXIT path. Surfacing goes
   in `.bashrc` (the devbox uses bash, not zsh), with the same lines in bash syntax. No osascript: the
   notifier is a no-op there and the `.bashrc` line is the only surface. If `vault-pull` skipped the
   pull (dirty tree), the check still runs on HEAD, and the line says HEAD is not current. Confirm
   `/usr/bin/python3` ≥ 3.9 first. The framework reaches the devbox by a laptop push to a temp branch,
   then `merge --ff-only` (its GitHub key is interactive-only).
3. **Prevent at the remote writers (later; separate repos).** In the private `wiki-remote` service's
   capture path (devbox), the public fork's, and `obsidian-wiki-server`'s `create_note`/`update_note`
   if they commit: render the note and run `check_text` on it before committing, using a vendored
   copy of the checker pinned by sha, with a test that its sha equals the framework's `fm_sha256`.
   **A capture is never dropped:** on an issue, commit the raw utterance under a known-safe minimal
   frontmatter (or to a durable dead-letter file), then reply in Slack with the reason. A voice
   utterance cannot be retyped, and the Slack reply itself can fail. The utterance is already fenced,
   so an issue there points at the service's own template code. Deferred: captures are templated (low
   risk) and Phase 1 detects anything that slips through.

## Decisions (Travis, 2026-12-02: all as recommended)

1. Full tree every run. 2. Versioned scripts, installed and pinned by `install-vault-hooks.sh`
(refined: into the hooks dir, always overwritten, sha-checked before each run). 3. macOS notification
on transition only (refined: fixed text, no page content). 4. Phase 3 later.

## Risks

- A page broken by design keeps the red line on. Fix the page; there is no ignore list, on purpose.
- A checker regression that flags everything shows as a count near 355 in the red line; the
  self-test catches one that flags nothing.
- Review arms were all same-family; Codex review is Travis-run.

## v1 → v2 changes (finding → change)

| Finding (arms that raised it; skeptic) | Change |
|---|---|
| Malformed state cleared by a successful sync (planted; reliability, rollout, mechanism) | Cleared only by exit 0; persistence test |
| Check before integration reads old HEAD (planted; all three lenses) | EXIT trap after integration; resolved sha |
| Installer copies only when absent (planted; all three lenses) | Always overwrite, pin script shas, verify before run |
| Heartbeat never written; missing file silent (reliability, rollout, mechanism) | Written on 0 and 3; missing = its own line |
| No timeout; launchd blocks scheduled runs while a hang lives (reliability, mechanism; skeptic: partly, logout clears it) | 60 s alarm; timeout = unchecked |
| `cat-file` pipe deadlock past ~131-152 KB (mechanism; skeptic confirmed) | Single `communicate()` with timeout, requests by oid |
| AppleScript injection via page text in a notification (reliability; skeptic confirmed on a copy) | Fixed notification text; `notify()` hardened to `argv` |
| Transition undefined (reliability, rollout, mechanism) | Hash of full issue set; tests for each transition |
| Push rejected after integration skips the check (reliability, mechanism; skeptic confirmed) | EXIT trap runs on fail paths |
| Script-missing skip fails open, incl. today's hub check (reliability, rollout, blind; skeptic partly) | vault-sync writes `unchecked` for either |
| Degeneracy guarded one way (reliability, blind) | Self-test, independent count, N floor |
| Replace refs, newline paths, shared decode (mechanism; skeptic partly on replace) | `--no-replace-objects`, escaping, `check_bytes` |
| Phase 3 refusal can lose a capture (rollout) | Never drop; dead-letter commit, then reply |
| Devbox uses bash, no osascript, outdated hook (rollout; skeptic confirmed bash) | Phase 2 in `.bashrc`, no-op notifier; reinstall hook now |
| Untraced calibration figure (mechanism, reliability) | Committed opt-in harness with stated meaning |
| Hook-armed and stale-install visibility (blind) | Hook-armed unchecked reason; stale-install line |

## v3: hardening after the Fable 5.2 zero-context validation (2026-12-02)

A second, independent validation (all arms Fable 5.2, no build context, an outside-cases arm that
wrote 45 scenarios before reading the tests, a lead that verified every claim on the deployed copy)
returned "yes, with conditions": the historic shapes and the sync routes worked, but six paths left
`main` broken with a quiet login. Each is fixed with a test that failed first:

| Finding | Fix |
|---|---|
| L13: vault-sync auto-committed an in-progress merge (conflict markers pushed) | refuse while MERGE_HEAD, CHERRY_PICK_HEAD, REVERT_HEAD or a rebase dir exists, or paths are unmerged; checker flags conflict markers |
| L6: a side branch or detached HEAD cleared the red line | the backstop checks `refs/heads/main`, never HEAD |
| L12: the page-count floor latched, hiding a later bad page | a drop is a one-run warning beside a completed scan |
| L10/L14: unwritable state dir, stale lock, unbounded fetch/push were silent | failed state writes exit 4; the lock holds its owner's pid and is reclaimed when the owner is dead; lock creation failure notifies and exits 1; fetch and push run under the process-group timeout |
| L4: the installer pinned its own uncommitted hook edit; non-git checkout passed | the installer refuses its own uncommitted edits and any non-git checkout |
| L8: stale-install covered one file; login lines unpinned; garbage heartbeat silent | every pinned file is compared with the framework; `login_sha256` and `installer_sha256` pinned and verified (the zshrc block verifies the login lines before sourcing them); a heartbeat counts only in its exact shape |
| L11: 18 of 31 parser-rejected shapes passed | a structural YAML-subset pass (indentation, block scalars, multi-line quoted values, flow maps, quoted keys, tabs, reserved characters); 0 false positives over the 4,192-blob history, 31/31 on the reviewer's corpus |
| L5, L7, L9, L15, L16 (should-fix) | lenient opener and bare CR; hook problems reported beside a completed scan; file-mode self-test and explicit symlink-only pass; older zsh lines print state text raw; vault-sync vendored as `scripts/vault-sync` so CI runs its tests, with a local tripwire that the deployed copy is identical |

## v4: a real parser, after the second zero-context run (2026-12-02)

The re-run confirmed 7 of 8 earlier failures fixed and the plumbing sound, and showed the hand-written
YAML subset failing in both directions on an outside corpus (19 valid shapes blocked, 26 broken ones
passed; none in the vault yet). Decision (Travis): vendor a real parser.

- `obsidian_wiki/_vendor/yaml`: PyYAML 6.0.3 pure Python (MIT; provenance and RECORD hashes in
  `_vendor/README.md`), pinned by `_VENDOR_MANIFEST` inside the checker, loaded privately, `BaseLoader`
  only. Adjusted to YAML 1.2 (tabs as separation space, U+0085/2028/2029 as ordinary characters,
  duplicate keys and non-core tags rejected). Calibrated against js-yaml 4.2, not PyYAML (that would
  compare the checker with itself): 4,194 historical blobs 0 FP / 0 FN; 253 outside cases agree except
  the documented by-design flags; 19,000 emitter-generated valid documents (PyYAML and Psych) 0 flags.
- N3 install from `git show HEAD:` and refuse a checkout that is not its repository's top level; N4 an
  unverifiable install check is a yellow line; N5 the lock owner is pid plus start time (ps pads
  `lstart`, read trims it: caught by a test); N6 refuse a hooks dir inside the vault; N7 the running
  vault-sync is compared with the framework; N8 file lists instead of argv; N9 control bytes stored
  escaped; N10 `.MD`/`.markdown` checked; N12 a zero or bad timeout falls back to the default; N14
  SIGPIPE ignored; the backstop honours the notifier seam. Not changed (git behaviour, surfaced by the
  failure counter): N11 an ignored file overwritten by an incoming tracked file; N13 a non-UTF-8 path
  from a remote failing the fast-forward on APFS.

## v5: third zero-context run (2026-12-02)

The third run found the plumbing sound and every earlier failure fixed except where the parser's YAML
1.1 heritage showed. Changes, each tested and labelled in `tests/data/frontmatter-cases.json`:

- The checks run on the parse tree, never on constructed data (no "unhashable key" on `{{title}}`,
  `[a, b]: c` or recursive aliases). YAML 1.2 rules added: `?` inside flow scalars (one marked patch in
  the vendored `scanner.py`, re-pinned); tab retry narrowed (a tab-only line between block-scalar
  lines and `-<tab>key: v` stay errors); core tags whitelisted and checked against their value;
  duplicate keys by resolved identity; merge keys must merge mappings; a nested list used as a key
  (`- [[A]]: note`) is an error; a multi-line plain value in a flow collection must be indented past
  its start. The stray-quote rule now covers flow lists only (`- Dell 27"` is honest data).
- The vendored parser loads only from the verified source bytes through its own finder and loader:
  any entry beside the pinned files (a `__pycache__`, a `cyaml` module or package) refuses to run.
- Installer: verifies its own running bytes against HEAD and reads git with replace refs off (F6);
  case-insensitive inside-vault check (F14). Backstop: a pinned file missing at the framework's HEAD
  counts as stale (F15). vault-sync: logs through `/bin/echo` (a builtin echo to a closed pipe left
  text in bash's buffer that leaked into `$(...)` and state files: F7, reproduced); lock start time
  read under `TZ=UTC LC_ALL=C` (F10); only `^[1-9][0-9]{0,5}$` timeouts (F11); refuses to auto-commit
  when the pre-commit hook is not armed or not the pinned one (F13).
- Labelled by design (PyYAML stricter than js-yaml, documented in the case file): keys longer than
  1024 characters, anchor redefinition, `.` in anchor names, `[::a]`; known gaps (PyYAML laxer): two
  exotic alias forms and a lone `[?]`.

## v6: no tab heuristic (2026-12-02)

The re-run of the third arm's harness on v5 confirmed 16 of 19 items fixed and found the tab-rewrite
retry was itself a hand-rolled lexer that lost its place (after `[don't panic]` or `[C#]`) and then
passed tabs both parsers reject. Removed: every tab the parser cannot read is reported with the fix
("use spaces"), including the YAML 1.2 cases Obsidian would accept (45 outside cases now labelled as
deliberate flags; none in the vault or its history). Also: the duplicate-key scan is linear (it was
quadratic: 44k keys took 11 s), auto-commit output goes to a file so a closed pipe cannot fail the
commit, and a refused hooks dir leaves nothing inside the vault. Accepted and documented, not fixed:
anyone who can edit `PINNED` itself (the trust root) can defeat the pins, including its `python=`
line and the login pin; a symlinked page pointing outside the vault is not checked; a vault with zero
pages keeps a previous red line (the check reports zero-pages as could-not-run).
