"""Frontmatter parse gate: a dependency-free check that a page's YAML frontmatter is not broken.

Fork-local. Standalone ON PURPOSE: stdlib only and no package imports, because the vault
pre-commit hook copies this single file next to ``hub_contract.py``, pins its sha256, and runs
it with ``python3 -I`` on the staged pages (``scripts/install-vault-hooks.sh``). ``lint.py``
imports the same scanner, so ``malformed_frontmatter`` in the lint report and the commit gate
flag the same shapes (lint reports an unterminated block as ``missing_frontmatter``).

Scope is what has actually broken in this vault's history (checked against every .md blob):
a sync that prepends to a one-line ``sources: [...]`` list dropped an element's opening quote
(21a50c8, 2026-11-21; Psych rejects it, PyYAML and js-yaml load a stray quote) or left an empty
first element (``[, "..."]``, 290d09f..bc95ab9, 2026-10); and a top-level plain value holding
``: `` (``summary: ... every scale: thesis``), which every parser rejects. None is visible to a
regex field reader. Also caught: a frontmatter block that never closes. Symlinked pages are
skipped (their target is checked when it is staged).

Usage:  frontmatter_check.py [--root DIR] [--] FILE...   (absolute FILE paths ignore --root)
        frontmatter_check.py --git-tree SHA --repo DIR      (every .md blob of a commit; backstop)
Exit:   0 clean, 3 issues found (printed), 2 could not run (bad usage, no files, unreadable file,
        git failure or timeout, failed self-test). The summary line on stderr is
        ``frontmatter-check: N file(s), M issue(s)``, N counting pages actually read.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

_FLOW_WS = " \t\n"
_CLOSING_FENCE_RE = re.compile(r"\n---[ \t]*(?:\n|$)")
_OPENING_FENCE_RE = re.compile(r"---[ \t]*\n")
# A mapping key: double- or single-quoted, or plain (may contain spaces and colons not followed by
# space), followed by `:` and then space or end of line.
_KEY_RE = re.compile(
    r"""(?P<key>"(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|(?:[^\s#'"\[\]{},&*!|>%@`:-]|-\S|:\S)(?:[^:\n]|:(?=\S))*?)"""
    r"""[ \t]*:(?=[ \t]|$)[ \t]*(?P<val>.*)$"""
)
_BLOCK_SCALAR_RE = re.compile(r"[|>][+-]?[0-9]?[+-]?[ \t]*(?:#.*)?$")
_CONFLICT_RE = re.compile(r"^(?:<{7}|={7}|>{7})(?:[ \t]|$)")
_RESERVED_START = "*%@`"


def flow_list_issue(text: str, start: int, opener: str = "[") -> tuple[str | None, int]:
    """Scan a flow collection from just after its opening bracket.

    Returns ``(reason or None, index just past the collection)``. Quoted elements must close and be
    followed by ``,`` or a closing bracket; a plain element may not end in a double quote (a
    dropped opening quote leaves the closing one there); empty elements and mismatched or
    unbalanced brackets are flagged; nested collections are scanned, never skipped; only a comment
    may follow the outermost collection on its line. A colon in a plain element is allowed (YAML
    1.2 parsers and PyYAML accept ``[a:b]``). Tabs count as separation space.
    """
    closers = {"[": "]", "{": "}"}
    stack = [closers[opener]]
    i, n = start, len(text)
    expect_element = True
    value_pending = False  # just after `key:` inside a flow collection; an empty value is null
    while i < n:
        ch = text[i]
        if ch in _FLOW_WS:
            i += 1
            continue
        if ch == "#" and text[i - 1] in _FLOW_WS:
            nl = text.find("\n", i)
            i = n if nl == -1 else nl
            continue
        if ch in "]}":
            value_pending = False
            if ch != stack[-1]:
                return "mismatched closing bracket", i
            stack.pop()
            i += 1
            if not stack:
                end = text.find("\n", i)
                end = n if end == -1 else end
                rest = text[i:end]
                if rest.strip() and not rest.lstrip(" \t").startswith("#"):
                    return "text after the closing bracket", end
                return None, end
            expect_element = False
            continue
        if ch == ",":
            if expect_element and not value_pending:
                return "empty element (a leading or doubled comma)", i
            value_pending = False
            expect_element = True
            i += 1
            continue
        if not expect_element:
            return "text after an element (missing comma or dropped quote?)", i
        value_pending = False
        if ch in closers:
            stack.append(closers[ch])
            i += 1
            continue
        if ch in "\"'":
            i += 1
            while i < n:
                if ch == '"' and text[i] == "\\":
                    i += 2
                    continue
                if text[i] == ch:
                    if ch == "'" and i + 1 < n and text[i + 1] == "'":
                        i += 2
                        continue
                    break
                i += 1
            if i >= n:
                return "unterminated quoted element", n
            i += 1
            expect_element = False
            continue
        j = i
        while j < n and text[j] not in ",]}\n" and not (text[j] == "#" and text[j - 1] in _FLOW_WS):
            if text[j] == ":" and j + 1 < n and text[j + 1] in _FLOW_WS:
                break  # `key: value` inside a flow collection; the value is scanned on its own
            j += 1
        if text[i:j].rstrip().endswith('"'):
            return "stray double quote in an unquoted element (dropped opening quote?)", j
        if j < n and text[j] == ":":
            i = j + 1
            expect_element = True
            value_pending = True
            continue
        i = j
        expect_element = False
    return "unbalanced brackets", n


def plain_scalar_issue(value: str) -> str | None:
    """Why one line of a plain (unquoted) value cannot parse, or None.

    ``a: b`` and a trailing ``a:`` are rejected by every YAML parser ("mapping values are not
    allowed here"); a colon not followed by space (URLs, times) is fine; text after `` #`` is a
    comment and is ignored.
    """
    cut = re.search(r"[ \t]#", value)
    if cut:
        value = value[: cut.start()]
    value = value.rstrip()
    if re.search(r":[ \t]", value) or value.endswith(":"):
        return "': ' inside an unquoted value (quote the value)"
    return None


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def frontmatter_issues(frontmatter: str) -> list[dict[str, str]]:
    """Issues for a frontmatter block (no fences): a structural pass over the YAML subset pages use.

    Tracks indentation (block mappings and sequences), block scalars (``|``/``>``, whose content is
    free text), multi-line quoted values, flow collections, and plain values with their
    continuation lines. Reports one issue per broken construct, keyed by the top-level key.
    """
    issues: list[dict[str, str]] = []
    lines = frontmatter.split("\n")
    offsets, pos = [], 0
    for line in lines:
        offsets.append(pos)
        pos += len(line) + 1
    n = len(lines)
    top = ""

    def flag(reason: str) -> None:
        issues.append({"key": top, "issue": reason})

    def line_of(index: int) -> int:
        lo, hi = 0, n - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if offsets[mid] <= index:
                lo = mid
            else:
                hi = mid - 1
        return lo

    def value(i: int, col: int, text: str, owner: int) -> tuple[int, bool]:
        """Check a value starting at column ``col`` of line ``i``; ``owner`` is the indent that a
        continuation must exceed. Returns (next line index, opens a child block)."""
        if text == "" or text.startswith("#"):
            return i + 1, True
        if _BLOCK_SCALAR_RE.match(text):
            j = i + 1
            while j < n and (lines[j].strip() == "" or _indent(lines[j]) > owner):
                j += 1
            return j, False
        head = text[0]
        if head in "[{":
            reason, end = flow_list_issue(frontmatter, offsets[i] + col + 1, head)
            if reason:
                flag(reason)
            return line_of(min(end, len(frontmatter) - 1)) + 1, False
        if head in "\"'":
            k, end = offsets[i] + col + 1, len(frontmatter)
            while k < end:
                if head == '"' and frontmatter[k] == "\\":
                    k += 2
                    continue
                if frontmatter[k] == head:
                    if head == "'" and k + 1 < end and frontmatter[k + 1] == "'":
                        k += 2
                        continue
                    break
                k += 1
            if k >= end:
                flag("unterminated quoted value")
                return n, False
            j = line_of(k)
            rest = frontmatter[k + 1 : offsets[j] + len(lines[j])]
            if rest.strip() and not rest.lstrip(" \t").startswith("#"):
                flag("text after a closing quote")
            return j + 1, False
        if head in _RESERVED_START:
            flag(f"value starts with reserved character {head!r} (quote the value)")
        reason = plain_scalar_issue(text)
        if reason:
            flag(reason)
        j = i + 1
        while j < n and (lines[j].strip() == "" or (_indent(lines[j]) > owner and not lines[j].lstrip().startswith("#"))):
            if lines[j].strip():
                reason = plain_scalar_issue(lines[j].strip())
                if reason:
                    flag(reason)
            j += 1
        return j, False

    # Block structure: a stack of (indent, kind) contexts, kind "map" or "seq".
    stack: list[tuple[int, str]] = []
    child_open: int | None = None  # indent of a key or item whose child block may start next
    i = 0
    while i < n:
        raw = lines[i]
        stripped = raw.strip()
        if stripped == "" or stripped.startswith("#"):
            i += 1
            continue
        if _CONFLICT_RE.match(raw):
            flag("merge conflict marker")
            i += 1
            continue
        lead = raw[: len(raw) - len(raw.lstrip(" \t"))]
        if "\t" in lead:
            flag("tab in indentation")
            i += 1
            continue
        ind = len(lead)
        body = raw[ind:]
        if ind == 0:
            top = ""
        while stack and stack[-1][0] > ind:
            stack.pop()
        is_item = body == "-" or body.startswith("- ")
        kind = "seq" if is_item else "map"
        # `key:` followed by `- item` lines at the key's own indent, then the mapping resumes.
        if kind == "map" and len(stack) >= 2 and stack[-1] == (ind, "seq") and stack[-2] == (ind, "map"):
            stack.pop()
        if not stack:
            if ind != 0:
                flag("unexpected indentation")
                i += 1
                continue
            stack.append((0, kind))
        elif stack[-1][0] < ind:
            if child_open is None or ind <= child_open and not (is_item and ind == child_open):
                flag("unexpected indentation")
                i += 1
                continue
            stack.append((ind, kind))
        elif stack[-1][1] != kind:
            if not (is_item and child_open is not None and ind == child_open):
                flag("mixed mapping and sequence at one indentation")
                i += 1
                continue
            stack.append((ind, kind))
        child_open = None
        if is_item:
            col = ind + 2 if body.startswith("- ") else ind + 1
            content = body[2:].lstrip(" ") if body.startswith("- ") else ""
            col += len(body[2:]) - len(content) if body.startswith("- ") else 0
            m = _KEY_RE.match(content) if content and content[0] not in "[{\"'" else None
            if m:
                stack.append((col, "map"))
                i, opens = value(i, col + m.start("val"), m.group("val"), col)
                child_open = col if opens else None
            else:
                i, opens = value(i, col, content, ind)
                child_open = ind if opens else None
            continue
        m = _KEY_RE.match(body)
        if not m:
            flag("line is not a 'key: value' pair")
            i += 1
            continue
        if ind == 0:
            key = m.group("key")
            top = key[1:-1] if key[:1] in "\"'" else key
        i, opens = value(i, ind + m.start("val"), m.group("val"), ind)
        child_open = ind if opens else None
    return issues


def check_text(text: str) -> list[dict[str, str]]:
    """Issues for a whole page. A page with no frontmatter has none to break."""
    if text.startswith("﻿"):
        text = text[1:]
    opening = _OPENING_FENCE_RE.match(text)
    if not opening:
        return []
    close = _CLOSING_FENCE_RE.search(text, opening.end() - 1)
    if close is None:
        return [{"key": "", "issue": "unterminated frontmatter (no closing ---)"}]
    return frontmatter_issues(text[opening.end() : close.start() + 1])


# A page that must always be flagged; checked before any pass is trusted (the backstop's self-test).
_KNOWN_BAD = '---\nsources: ["a (2026-11-21)", b c (2026-11-14)", "d"]\n---\n'
_GIT_TIMEOUT = 50


def _escape(name: str) -> str:
    """One page per output line: a newline in a path must not split it."""
    return name.replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r")


def check_bytes(raw: bytes) -> list[dict[str, str]]:
    """The single decode path shared by the hook and the backstop: strict UTF-8, CRLF to LF."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return [{"key": "", "issue": "not valid UTF-8"}]
    return check_text(text.replace("\r\n", "\n").replace("\r", "\n"))


def _report(name: str, raw: bytes) -> int:
    issues = check_bytes(raw)
    for issue in issues:
        key = f"{issue['key']}: " if issue["key"] else ""
        print(f"{_escape(name)}: {key}{issue['issue']}")
    return len(issues)


def git_tree(rev: str, repo: str) -> int:
    """Check every .md blob (mode 100644/100755) of commit ``rev`` in ``repo``.

    Reads git objects, never the working tree. ``--no-replace-objects`` so a replace ref cannot
    substitute content; blobs are requested by oid through one ``communicate()`` (writing every
    request before reading deadlocks past ~131-152 KB of requests); both calls time out.
    """
    if not check_text(_KNOWN_BAD):
        print("frontmatter-check: self-test failed; the scanner flags nothing", file=sys.stderr)
        return 2
    base = ["git", "--no-replace-objects", "-C", repo]
    try:
        listed = subprocess.run(
            base + ["ls-tree", "-r", "-z", "--full-tree", rev], capture_output=True, timeout=_GIT_TIMEOUT
        )
        if listed.returncode != 0:
            print(f"frontmatter-check: git ls-tree failed: {listed.stderr.decode(errors='replace').strip()}", file=sys.stderr)
            return 2
        entries = []
        for record in listed.stdout.split(b"\0"):
            if not record:
                continue
            meta, _, path = record.partition(b"\t")
            mode, kind, oid = meta.split(b" ")
            if kind == b"blob" and mode in (b"100644", b"100755") and path.endswith(b".md"):
                entries.append((path.decode("utf-8", "surrogateescape"), oid))
        if not entries:
            print("frontmatter-check: 0 file(s); nothing checked is not a pass", file=sys.stderr)
            return 2
        batch = subprocess.run(
            base + ["cat-file", "--batch"],
            input=b"".join(oid + b"\n" for _, oid in entries),
            capture_output=True,
            timeout=_GIT_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"frontmatter-check: git failed: {exc}", file=sys.stderr)
        return 2
    if batch.returncode != 0:
        print("frontmatter-check: git cat-file failed", file=sys.stderr)
        return 2
    data, pos, found = batch.stdout, 0, 0
    for name, oid in entries:
        end = data.find(b"\n", pos)
        header = data[pos:end].split(b" ")
        if end < 0 or len(header) != 3 or header[0] != oid or header[1] != b"blob":
            print(f"frontmatter-check: unexpected cat-file output for {_escape(name)}", file=sys.stderr)
            return 2
        size = int(header[2])
        raw = data[end + 1 : end + 1 + size]
        pos = end + 1 + size + 1
        found += _report(name, raw)
    print(f"frontmatter-check: {len(entries)} file(s), {found} issue(s)", file=sys.stderr)
    return 3 if found else 0


def main(argv: list[str]) -> int:
    args = list(argv)
    if args[:1] == ["--git-tree"]:
        if len(args) != 4 or args[2] != "--repo":
            print("usage: frontmatter_check.py --git-tree SHA --repo DIR", file=sys.stderr)
            return 2
        return git_tree(args[1], args[3])
    root = Path(".")
    if args[:1] == ["--root"]:
        if len(args) < 2:
            print("usage: frontmatter_check.py [--root DIR] FILE...", file=sys.stderr)
            return 2
        root = Path(args[1])
        args = args[2:]
    if args[:1] == ["--"]:
        args = args[1:]
    if not args:
        print("frontmatter-check: no files given; nothing checked is not a pass", file=sys.stderr)
        return 2
    if not check_text(_KNOWN_BAD):
        print("frontmatter-check: self-test failed; the scanner flags nothing", file=sys.stderr)
        return 2
    found = read = links = 0
    for name in args:
        path = root / name
        if path.is_symlink():
            print(f"frontmatter-check: skipping symlink {_escape(name)}", file=sys.stderr)
            links += 1
            continue
        try:
            raw = path.read_bytes()
        except OSError as exc:
            print(f"frontmatter-check: cannot read {_escape(name)}: {exc}", file=sys.stderr)
            return 2
        read += 1
        found += _report(name, raw)
    print(f"frontmatter-check: {read} file(s), {found} issue(s)", file=sys.stderr)
    if read == 0 and links != len(args):
        return 2  # nothing read and not because every page was a symlink: not a pass
    if read == 0:
        print(f"frontmatter-check: only symlinks ({links}); their targets are checked when staged", file=sys.stderr)
    return 3 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
