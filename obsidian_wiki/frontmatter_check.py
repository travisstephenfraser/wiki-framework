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
Exit:   0 clean, 3 issues found (printed), 2 could not run (bad usage, no files, unreadable file).
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

_FLOW_START_RE = re.compile(r"^([A-Za-z_][\w-]*):[ \t]*\[")
_SCALAR_RE = re.compile(r"^([A-Za-z_][\w-]*):[ \t]+(\S.*?)[ \t]*$")
_NOT_PLAIN = "\"'[{|>&*!%@`#"
_FLOW_WS = " \t\n"
_CLOSING_FENCE_RE = re.compile(r"\n---[ \t]*(?:\n|$)")


def flow_list_issue(text: str, start: int) -> str | None:
    """Scan a flow sequence from just after its opening ``[``; return why it is malformed, or None.

    Quoted elements must close and be followed by ``,`` or a closing bracket; plain elements may
    not contain a double quote; brackets must balance before the frontmatter ends; only a comment
    may follow the list. Nested ``[...]``/``{...}`` are scanned, never skipped. A colon in a
    plain element is allowed (YAML 1.2 parsers and PyYAML accept ``[a:b]``). Tabs count as
    separation space, as YAML 1.2 says.
    """
    closers = {"[": "]", "{": "}"}
    stack = ["]"]
    i, n = start, len(text)
    expect_element = True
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
            if ch != stack[-1]:
                return "mismatched closing bracket"
            stack.pop()
            i += 1
            if not stack:
                rest = text[i : (text.find("\n", i) if "\n" in text[i:] else n)]
                if rest.strip() and not rest.lstrip(" \t").startswith("#"):
                    return "text after the closing bracket"
                return None
            expect_element = False
            continue
        if ch == ",":
            if expect_element:
                return "empty element (a leading or doubled comma)"
            expect_element = True
            i += 1
            continue
        if not expect_element:
            return "text after an element (missing comma or dropped quote?)"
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
                return "unterminated quoted element"
            i += 1
            expect_element = False
            continue
        j = i
        while (
            j < n
            and text[j] not in ",]}\n"
            and not (text[j] == "#" and text[j - 1] in _FLOW_WS)
        ):
            j += 1
        if '"' in text[i:j]:
            return "stray double quote in an unquoted element (dropped opening quote?)"
        i = j
        expect_element = False
    return "unbalanced brackets"


def plain_scalar_issue(value: str) -> str | None:
    """Why a top-level single-line plain value cannot parse, or None.

    ``key: a: b`` and ``key: a:`` are rejected by every YAML parser ("mapping values are not
    allowed here"). A colon not followed by space (URLs, times) is fine; text after `` #`` is a
    comment and is ignored.
    """
    if not value or value[0] in _NOT_PLAIN:
        return None
    cut = re.search(r"[ \t]#", value)
    if cut:
        value = value[: cut.start()].rstrip()
    if re.search(r":[ \t]", value) or value.endswith(":"):
        return "': ' inside an unquoted value (quote the value)"
    return None


def frontmatter_issues(frontmatter: str) -> list[dict[str, str]]:
    """Issues for a frontmatter block (no fences): top-level flow lists and plain values."""
    issues = []
    offset = 0
    for line in frontmatter.splitlines(keepends=True):
        match = _FLOW_START_RE.match(line)
        if match:
            reason = flow_list_issue(frontmatter, offset + match.end())
            if reason:
                issues.append({"key": match.group(1), "issue": reason})
        else:
            scalar = _SCALAR_RE.match(line.rstrip("\n"))
            if scalar:
                reason = plain_scalar_issue(scalar.group(2))
                if reason:
                    issues.append({"key": scalar.group(1), "issue": reason})
        offset += len(line)
    return issues


def check_text(text: str) -> list[dict[str, str]]:
    """Issues for a whole page. A page with no frontmatter has none to break."""
    if text.startswith("﻿"):
        text = text[1:]
    if not text.startswith("---\n"):
        return []
    close = _CLOSING_FENCE_RE.search(text, 3)
    if close is None:
        return [{"key": "", "issue": "unterminated frontmatter (no closing ---)"}]
    return frontmatter_issues(text[4 : close.start() + 1])


def main(argv: list[str]) -> int:
    args = list(argv)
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
    found = 0
    for name in args:
        path = root / name
        if path.is_symlink():
            print(f"frontmatter-check: skipping symlink {name}", file=sys.stderr)
            continue
        try:
            raw = path.read_bytes()
        except OSError as exc:
            print(f"frontmatter-check: cannot read {name}: {exc}", file=sys.stderr)
            return 2
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            print(f"{name}: not valid UTF-8")
            found += 1
            continue
        text = text.replace("\r\n", "\n")
        for issue in check_text(text):
            key = f"{issue['key']}: " if issue["key"] else ""
            print(f"{name}: {key}{issue['issue']}")
            found += 1
    print(f"frontmatter-check: {len(args)} file(s), {found} issue(s)", file=sys.stderr)
    return 3 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
