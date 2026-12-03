#!/bin/bash
# install-vault-hooks.sh — install the vault pre-commit hook (frontmatter parse gate + hub contract).
#
#   scripts/install-vault-hooks.sh <vault-repo>
#
# Copies obsidian_wiki/hub_contract.py and obsidian_wiki/frontmatter_check.py from THIS
# checkout into a local, untracked hooks directory (default ~/.config/vault-hooks; never inside
# the synced vault, so a push from another machine can never change code that runs here),
# records their sha256 and the framework commit, writes a pre-commit hook, and points the
# vault's core.hooksPath at it. The hook checks every staged .md page's frontmatter on every
# commit (skills, hand edits and the vault-sync auto-commit alike), then the hub contract.
# It also installs the post-sync backstops vault-sync runs from this directory
# (scripts/vault-frontmatter-check, scripts/vault-hub-check) and the zsh login lines
# (scripts/frontmatter-login.zsh). Every file is always overwritten, and the scripts and the
# generated hook are sha-pinned too (fmcheck_sha256, hubcheck_sha256, hook_sha256).
# The hook never reads the framework working tree; re-run this after reviewing a new
# checker version.
#
# Env: VAULT_HOOKS_DIR (install dir), VAULT_HOOKS_PYTHON (interpreter; stdlib only, >=3.9).
set -euo pipefail

VAULT=${1:?usage: install-vault-hooks.sh <vault-repo>}
HERE=$(cd "$(dirname "$0")/.." && pwd)
DEST=${VAULT_HOOKS_DIR:-$HOME/.config/vault-hooks}
PY=${VAULT_HOOKS_PYTHON:-$(command -v python3)}

sha256() { if command -v sha256sum >/dev/null; then sha256sum "$1"; else shasum -a 256 "$1"; fi | cut -d' ' -f1; }

git -C "$VAULT" rev-parse --git-dir >/dev/null
# Install only reviewed, committed code. Outside a git checkout nothing can be shown committed, so
# refuse rather than let `git status` fail into an empty (passing) answer.
git -C "$HERE" rev-parse --verify --quiet HEAD >/dev/null \
  || { echo "refusing: $HERE is not a git checkout with a commit; install only reviewed, committed code" >&2; exit 1; }
# Every git read below ignores replace refs (`git replace` could substitute reviewed content).
export GIT_NO_REPLACE_OBJECTS=1
# The checkout must be its own repository, not an ignored folder inside some other one.
[ "$(cd "$(git -C "$HERE" rev-parse --show-toplevel)" && pwd -P)" = "$(cd "$HERE" && pwd -P)" ] \
  || { echo "refusing: $HERE is not the top level of its git repository" >&2; exit 1; }
# This very script embeds the hook it installs: it must itself be the committed version, byte for
# byte (an assume-unchanged edit is invisible to `git status`).
self_head=$(git -C "$HERE" show HEAD:scripts/install-vault-hooks.sh | if command -v sha256sum >/dev/null; then sha256sum; else shasum -a 256; fi | cut -d' ' -f1)
[ -n "$self_head" ] && [ "$self_head" = "$(sha256 "$0")" ] \
  || { echo "refusing: this installer differs from the committed scripts/install-vault-hooks.sh" >&2; exit 1; }
for f in obsidian_wiki/hub_contract.py obsidian_wiki/frontmatter_check.py obsidian_wiki/_vendor \
         scripts/install-vault-hooks.sh scripts/vault-frontmatter-check scripts/vault-hub-check \
         scripts/frontmatter-login.zsh; do
  st=$(git -C "$HERE" status --porcelain -- "$f") || { echo "refusing: git status failed for $f" >&2; exit 1; }
  if [ -n "$st" ]; then
    echo "refusing: $f has uncommitted changes; install only reviewed, committed code" >&2
    exit 1
  fi
done
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' \
  || { echo "refusing: $PY is older than Python 3.9" >&2; exit 1; }

# The hooks dir must live outside the vault: inside it, the sync job would commit and push it, and a
# remote edit of a script together with PINNED would then run here.
vault_real=$(cd "$VAULT" && pwd -P)
# Resolve DEST through its nearest existing ancestor, so a refusal creates nothing inside the vault.
probe="$DEST"; tail_part=""
while [ ! -d "$probe" ]; do tail_part="/$(basename "$probe")$tail_part"; probe=$(dirname "$probe"); done
dest_real="$(cd "$probe" && pwd -P)$tail_part"
# Compared case-insensitively: on macOS's default file system /V/hooks and /v/hooks are one folder.
lower() { printf '%s' "$1" | tr 'A-Z' 'a-z'; }
case "$(lower "$dest_real")/" in "$(lower "$vault_real")"/*) echo "refusing: hooks dir $DEST is inside the vault" >&2; exit 1 ;; esac
mkdir -p "$DEST" || { echo "refusing: cannot create $DEST" >&2; exit 1; }
existing=$(git -C "$VAULT" config --get core.hooksPath || true)
if [ -n "$existing" ] && [ "$existing" != "$DEST" ]; then
  echo "refusing: $VAULT already sets core.hooksPath=$existing" >&2
  exit 1
fi
if [ -z "$existing" ]; then
  # core.hooksPath replaces .git/hooks entirely; never silently disable a real hook.
  hookdir=$(cd "$VAULT" && cd "$(git rev-parse --git-path hooks)" && pwd)
  for h in "$hookdir"/*; do
    case "$h" in *.sample) ;; *) [ -e "$h" ] && { echo "refusing: existing hook $h would be bypassed" >&2; exit 1; } ;; esac
  done
fi

mkdir -p "$DEST"
# Install the COMMITTED content (git show HEAD:), never the working tree: an assume-unchanged or
# skip-worktree edit is invisible to `git status` but not to cp.
show() { git -C "$HERE" show "HEAD:$1" > "$2" || { echo "refusing: cannot read $1 at HEAD" >&2; exit 1; }; }
show obsidian_wiki/hub_contract.py "$DEST/hub_contract.py"
show obsidian_wiki/frontmatter_check.py "$DEST/frontmatter_check.py"
for s in vault-frontmatter-check vault-hub-check; do
  show "scripts/$s" "$DEST/$s"
  chmod +x "$DEST/$s"
done
show scripts/frontmatter-login.zsh "$DEST/frontmatter-login.zsh"
VTMP=$(mktemp -d)
git -C "$HERE" archive HEAD obsidian_wiki/_vendor | tar -x -C "$VTMP" \
  || { echo "refusing: cannot read obsidian_wiki/_vendor at HEAD" >&2; rm -rf "$VTMP"; exit 1; }
rm -rf "$DEST/_vendor"
mv "$VTMP/obsidian_wiki/_vendor" "$DEST/_vendor"
rm -rf "$VTMP"
sha=$(sha256 "$DEST/hub_contract.py")
fm_sha=$(sha256 "$DEST/frontmatter_check.py")

cat > "$DEST/pre-commit" <<'HOOK'
#!/bin/bash
# Vault pre-commit (installed by install-vault-hooks.sh), on what will be committed:
#   1. every staged .md page's frontmatter must scan clean (frontmatter_check.py);
#   2. hub contracts on the staged tree (hub_contract.py).
# Fails closed: anything it cannot evaluate blocks. Guards mistakes, not an adversary:
# `git commit --no-verify` skips it.
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
PY=$(sed -n 's/^python=//p' "$DIR/PINNED")
sha256() { if command -v sha256sum >/dev/null; then sha256sum "$1"; else shasum -a 256 "$1"; fi | cut -d' ' -f1; }
block() { echo "Commit blocked: $1 Bypass deliberately with --no-verify."; exit 1; }
TMP=$(mktemp -d) || block "mktemp failed."
trap 'rm -rf "$TMP"' EXIT

# 1. Frontmatter parse gate: every staged page except deletions (a type change included). No
# pathspec: GIT_GLOB_PATHSPECS / --literal-pathspecs would change what '*.md' matches.
git diff --cached --name-only -z --diff-filter=d > "$TMP/staged" \
  || block "could not list staged pages for the frontmatter check."
# .md and .markdown in any case; the list goes to git and the checker as a NUL-separated file, so a
# commit of any size fits (no ARG_MAX).
: > "$TMP/md"
nfiles=0
while IFS= read -r -d '' f; do
  case "$(printf '%s' "$f" | tr 'A-Z' 'a-z')" in *.md|*.markdown) printf '%s\0' "$f" >> "$TMP/md"; nfiles=$((nfiles + 1)) ;; esac
done < "$TMP/staged"
if [ "$nfiles" -gt 0 ]; then
  [ -n "$(sed -n 's/^fm_sha256=//p' "$DIR/PINNED")" ] && [ -f "$DIR/frontmatter_check.py" ] \
    && [ "$(sed -n 's/^fm_sha256=//p' "$DIR/PINNED")" = "$(sha256 "$DIR/frontmatter_check.py")" ] \
    || block "frontmatter_check.py is missing or does not match its pinned sha256; re-run install-vault-hooks.sh after review."
  mkdir "$TMP/fm" && git checkout-index --prefix="$TMP/fm/" -z --stdin < "$TMP/md" \
    || block "could not export staged pages for the frontmatter check."
  env -i PATH=/opt/homebrew/bin:/usr/bin:/bin HOME="$HOME" "$PY" -I "$DIR/frontmatter_check.py" --root "$TMP/fm" --files-from "$TMP/md"
  rc=$?
  case $rc in
    0) ;;
    3) echo; block "malformed frontmatter (above). Fix the page (often a dropped quote in a one-line list)." ;;
    *) block "the frontmatter check could not run (exit $rc)." ;;
  esac
fi

# 2. Hub contract.

# Inert unless the staged tree registers a contracted hub. A git failure is not "absent".
staged=$(git ls-files -s -- _meta/hub-contracts.json) \
  || { echo "Commit blocked: could not read the index for the hub-contract check. Bypass deliberately with --no-verify."; exit 1; }
if [ -z "$staged" ]; then
  # Dropping the registry would silently switch enforcement off; make that a deliberate act.
  if git rev-parse --verify --quiet HEAD >/dev/null && git cat-file -e HEAD:_meta/hub-contracts.json 2>/dev/null; then
    echo "Commit blocked: this commit removes _meta/hub-contracts.json, which turns the hub contract off. If that is intended, commit with --no-verify."
    exit 1
  fi
  exit 0
fi

if [ "$(sed -n 's/^sha256=//p' "$DIR/PINNED")" != "$(sha256 "$DIR/hub_contract.py")" ]; then
  echo "Commit blocked: hub_contract.py does not match its pinned sha256; re-run install-vault-hooks.sh after review. Bypass deliberately with --no-verify."
  exit 1
fi
# checkout-index honours GIT_INDEX_FILE, so partial and `-a` commits check what will be committed.
mkdir "$TMP/tree" && git checkout-index -a --prefix="$TMP/tree/" \
  || { echo "Commit blocked: could not export the index for the hub-contract check. Bypass deliberately with --no-verify."; exit 1; }
REPO=$(git rev-parse --show-toplevel)
# Roll check against the last commit; a repository with no commits yet has nothing to roll from.
SINCE=(); git rev-parse --verify --quiet HEAD >/dev/null && SINCE=(--since HEAD --repo "$REPO")
# env -i: no inherited credentials (e.g. a deploy key's GIT_SSH_COMMAND) reach the checker.
env -i PATH=/opt/homebrew/bin:/usr/bin:/bin HOME="$HOME" "$PY" -I "$DIR/hub_contract.py" "$TMP/tree" ${SINCE[@]+"${SINCE[@]}"}
rc=$?
case $rc in
  0) exit 0 ;;
  3) echo; echo "Commit blocked: hub contract violation (above). Fix the routing, or bypass deliberately with --no-verify."; exit 1 ;;
  *) echo "Commit blocked: the hub-contract check could not run (exit $rc). Bypass deliberately with --no-verify."; exit 1 ;;
esac
HOOK
chmod +x "$DEST/pre-commit"
# PINNED last: the hook and the scripts it pins exist by now.
printf 'sha256=%s\nfm_sha256=%s\nfmcheck_sha256=%s\nhubcheck_sha256=%s\nhook_sha256=%s\nlogin_sha256=%s\ninstaller_sha256=%s\ncommit=%s\npython=%s\ninstalled=%s\n' \
  "$sha" "$fm_sha" "$(sha256 "$DEST/vault-frontmatter-check")" "$(sha256 "$DEST/vault-hub-check")" \
  "$(sha256 "$DEST/pre-commit")" "$(sha256 "$DEST/frontmatter-login.zsh")" \
  "$(git -C "$HERE" show HEAD:scripts/install-vault-hooks.sh | if command -v sha256sum >/dev/null; then sha256sum; else shasum -a 256; fi | cut -d' ' -f1)" \
  "$(git -C "$HERE" rev-parse HEAD)" "$PY" "$(date '+%Y-%m-%dT%H:%M:%S%z')" > "$DEST/PINNED"
git -C "$VAULT" config core.hooksPath "$DEST"
echo "installed: $DEST (hub_contract.py sha256 $sha); $VAULT core.hooksPath -> $DEST"
