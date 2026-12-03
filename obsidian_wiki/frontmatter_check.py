"""Frontmatter parse gate: does a page's YAML frontmatter actually parse, as Obsidian would read it?

Fork-local. Standalone ON PURPOSE: stdlib plus a vendored, sha-pinned PyYAML (pure Python, in
``_vendor/yaml`` next to this file) and no package imports, because the vault pre-commit hook copies
this file and ``_vendor/`` into a hooks directory, pins this file's sha256 (which pins the parser
through ``_VENDOR_MANIFEST``), and runs it with ``python3 -I`` on the staged pages
(``scripts/install-vault-hooks.sh``). ``lint.py`` imports the same checker.

The verdict is a real parse (PyYAML ``BaseLoader``: syntax and structure, every scalar a string),
adjusted to YAML 1.2, the family Obsidian's parser belongs to: tabs used as separation space are
allowed, U+0085/2028/2029 are ordinary characters, duplicate keys and explicit non-core tags are
errors. Plus the checks a parser cannot make: merge-conflict markers, a top level that is not a
mapping, a list item ending in an odd double quote (the trace of a dropped opening quote, which
parsers accept as corrupt data), and a block that never closes. Calibrated against js-yaml 4.2
(independent of PyYAML): every historical page version in the vault and 253 outside cases agree,
apart from the documented by-design flags (tests/data/frontmatter-cases.json).

Usage:  frontmatter_check.py [--root DIR] [--] FILE...   (absolute FILE paths ignore --root)
        frontmatter_check.py [--root DIR] --files-from LIST (NUL-separated; no ARG_MAX limit)
        frontmatter_check.py --git-tree SHA --repo DIR      (every .md/.markdown blob of a commit)
Exit:   0 clean, 3 issues found (printed), 2 could not run (bad usage, no files, unreadable file,
        git failure or timeout, failed self-test, parser not matching its pin). The summary line on
        stderr is ``frontmatter-check: N file(s), M issue(s)``, N counting pages actually read.
"""

from __future__ import annotations

import hashlib
import importlib.util
import re
import subprocess
import sys
from pathlib import Path

_CLOSING_FENCE_RE = re.compile(r"\n---[ \t]*(?:\n|$)")
_OPENING_FENCE_RE = re.compile(r"---[ \t]*\n")
_CONFLICT_RE = re.compile(r"^(?:<{7}|={7}|>{7})(?:[ \t]|$)")
_ODD_BREAKS_RE = re.compile("[\u0085\u2028\u2029]")
_CORE_TAG_PREFIX = "tag:yaml.org,2002:"
_TOP_KEY_RE = re.compile(r"""^("(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^\s#'"\-?:][^:]*?)[ \t]*:(?:[ \t]|$)""")

# The parser: PyYAML 6.0.3, pure Python, vendored next to this file (obsidian_wiki/_vendor/yaml in
# the framework, _vendor/yaml in the hooks dir). Pinned here by sha256, so pinning this file pins the
# parser; loaded under a private module name, so it never shadows or is shadowed by an installed yaml.
_VENDOR_DIR = Path(__file__).resolve().parent / "_vendor" / "yaml"
_VENDOR_MANIFEST = {
    "__init__.py": "b19dfcc333d6a75dfd73073901164507252f271b41d3b5f7d85510033a0547a7",
    "composer.py": "fcaa37d16afa783594794a5ab94193dcb720f503c19ce3d59539c8311189f453",
    "constructor.py": "90d8247da78b524c10618fd0e857f54f3d97570fe91b5c5513d024ef3faf88b0",
    "dumper.py": "3cb72d66563064ba7b5e679477046ebf89d8399d940670c8532f3e94a7cb17ea",
    "emitter.py": "8e086d694ede170837d5b1b407b45979aff6f40762f422a65eafd08e04290a44",
    "error.py": "021f73fada072546c4f63f8cf18a7181244ce4280b09cc15cc980b2d1176171a",
    "events.py": "e74fd392c810884e2ea7e94aa3f57e9c1cbeb402319083d0c58e6a0e1282787c",
    "loader.py": "5156becc8aa6905482218abf3e04869b835226db4763645fff3438fdbd5f1cdd",
    "nodes.py": "80f28d8fca4a09d87677882bde021820d9cf39a3b11a12405226211919cf13ce",
    "parser.py": "8a55a9e6fbe0a07146cef3990c8b45a068c3e83e369e1959ad9ca30306b4a09a",
    "reader.py": "d1d9b38ab3a20c6e17a38d519ee412ecaf6b918df18c78956ac7c330d4ea08dc",
    "representer.py": "22e58ff9c016f6c1ca1274b4802a926bcf78935060e1c813c5a0f021c6d143e6",
    "resolver.py": "f4bf9561f9b89961f1503d558385fbae30d12bfed565de9bf76c33abb63620a6",
    "scanner.py": "60433788b652690c17710460da5d91e0c753d3318fd85f5e1e42862a71f25906",
    "serializer.py": "0a1b85826854d35863e31808f0668abfabdf33606e8f06bd8bb7761401e3edc0",
    "tokens.py": "953408cd2570f0c83dc2fe39f7e4e388e41eeb05738aa69196a5f6ffcf6ba79e",
}
_yaml = None


def _vendored_yaml():
    """Load the pinned parser once; any mismatch raises (the caller treats that as could-not-run)."""
    global _yaml
    if _yaml is not None:
        return _yaml
    present = {p.name for p in _VENDOR_DIR.glob("*.py")}
    if present != set(_VENDOR_MANIFEST):
        raise RuntimeError(f"vendored parser files differ from the pin: {sorted(present ^ set(_VENDOR_MANIFEST))}")
    for name, digest in _VENDOR_MANIFEST.items():
        if hashlib.sha256((_VENDOR_DIR / name).read_bytes()).hexdigest() != digest:
            raise RuntimeError(f"vendored parser file {name} does not match its pin")
    spec = importlib.util.spec_from_file_location(
        "_frontmatter_check_yaml", _VENDOR_DIR / "__init__.py", submodule_search_locations=[str(_VENDOR_DIR)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    write_bytecode, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = write_bytecode
    if getattr(module, "__with_libyaml__", False):
        raise RuntimeError("vendored parser loaded libyaml; expected the pure-Python parser")
    _yaml = module
    return module


def _top_key(lines: list[str], index: int) -> str:
    for k in range(min(index, len(lines) - 1), -1, -1):
        match = _TOP_KEY_RE.match(lines[k])
        if match:
            key = match.group(1)
            return key[1:-1] if key[:1] in "\"'" else key
    return ""


def _stray_quote_keys(data: dict) -> list[str]:
    """Top-level keys holding a list item that ends in a double quote it did not start with: the
    trace a dropped opening quote leaves (`["a", b c (x)", "d"]` loads `b c (x)"`). Parsers accept
    it; the data is corrupt. Walks shared nodes once (YAML aliases must not blow this up)."""
    seen: set[int] = set()

    def stray(value) -> bool:
        if id(value) in seen:
            return False
        seen.add(id(value))
        if isinstance(value, list):
            return any(
                (isinstance(item, str) and _odd_quote_end(item)) or stray(item)
                for item in value
            )
        if isinstance(value, dict):
            return any(stray(v) for v in value.values())
        return False

    return [str(key) for key, value in data.items() if stray(value)]


def _odd_quote_end(item: str) -> bool:
    return item.endswith('"') and not item.startswith('"') and item.count('"') % 2 == 1


def _node_issues(yaml, root) -> list[str]:
    """Issues only the node graph shows: duplicate keys (YAML 1.2 parsers, Obsidian's among them,
    reject them; PyYAML keeps the last) and explicit tags outside the core schema (`!important`)."""
    found, seen, stack = [], set(), [root]
    while stack:
        node = stack.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        if not node.tag.startswith(_CORE_TAG_PREFIX):
            found.append(f"unknown tag {node.tag!r} (quote the value)")
        if isinstance(node, yaml.MappingNode):
            keys = [k.value for k, _ in node.value if isinstance(k, yaml.ScalarNode)]
            dupes = sorted({k for k in keys if keys.count(k) > 1})
            if dupes:
                found.append(f"duplicate key {dupes[0]!r}")
            stack.extend(v for pair in node.value for v in pair)
        elif isinstance(node, yaml.SequenceNode):
            stack.extend(node.value)
    return found


def _untab(frontmatter: str) -> str:
    """YAML 1.2 (Obsidian) allows tabs as separation space; PyYAML (1.1) rejects some. Tabs in
    indentation stay (invalid in both); others become spaces; whitespace-only lines become empty."""
    out = []
    for line in frontmatter.split("\n"):
        body = line.lstrip(" \t")
        lead = line[: len(line) - len(body)]
        out.append("" if not body else lead + body.replace("\t", " "))
    return "\n".join(out)


def _parse(yaml, text: str):
    loader = yaml.BaseLoader(text)
    try:
        node = loader.get_single_node()
        if node is None:
            return None, []
        return loader.construct_document(node), _node_issues(yaml, node)
    finally:
        loader.dispose()


def frontmatter_issues(frontmatter: str) -> list[dict[str, str]]:
    """Issues for a frontmatter block (no fences): conflict markers, then a real YAML parse
    (syntax and structure only: BaseLoader, every scalar a string), then two data checks the parser
    cannot make: the top level must be a mapping, and no list item may carry a stray closing quote."""
    lines = frontmatter.split("\n")
    markers = [
        {"key": _top_key(lines, i), "issue": "merge conflict marker"}
        for i, line in enumerate(lines)
        if _CONFLICT_RE.match(line)
    ]
    if markers:
        return markers
    # YAML 1.1 (PyYAML) treats U+0085/2028/2029 as line breaks; YAML 1.2 (Obsidian) treats them as
    # ordinary characters. Parse with 1.2 semantics: inside quotes they stay valid, in a plain value
    # they no longer split the line.
    frontmatter = _ODD_BREAKS_RE.sub(" ", frontmatter)
    yaml = _vendored_yaml()
    try:
        try:
            data, node_issues = _parse(yaml, frontmatter)
        except yaml.YAMLError as exc:
            # By class name: submodule attributes are not reliable on a privately named package.
            tab_error = type(exc).__name__ == "ScannerError" and ("\\t" in str(exc) or "tab" in str(exc))
            if not tab_error or "\t" not in frontmatter:
                raise
            data, node_issues = _parse(yaml, _untab(frontmatter))
    except yaml.YAMLError as exc:
        # The start of the broken construct (context) names the key; where scanning gave up may be
        # several keys later (an unterminated quote runs on to the end).
        mark = getattr(exc, "context_mark", None) or getattr(exc, "problem_mark", None)
        line = mark.line if mark is not None else 0
        problem = getattr(exc, "problem", None) or str(exc).strip().splitlines()[0]
        return [{"key": _top_key(lines, line), "issue": f"not valid YAML: {problem} (frontmatter line {line + 1})"}]
    except RecursionError:
        return [{"key": "", "issue": "not valid YAML: nested too deeply"}]
    if node_issues:
        return [{"key": "", "issue": issue} for issue in node_issues]
    if data is None:
        return []
    if not isinstance(data, dict):
        return [{"key": "", "issue": "frontmatter is not a 'key: value' mapping"}]
    return [
        {"key": key, "issue": "stray double quote at the end of a list item (dropped opening quote?)"}
        for key in _stray_quote_keys(data)
    ]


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


def _escape(text: str) -> str:
    """One page per output line, inert in a terminal: backslash, newline and every other control
    character (C0, DEL, C1) are written as escapes, so a remote-written path cannot split a line or
    send terminal escape sequences through the state file."""
    out = []
    for ch in text:
        if ch == "\\":
            out.append("\\\\")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ord(ch) < 0x20 or 0x7F <= ord(ch) < 0xA0:
            out.append(f"\\x{ord(ch):02x}")
        else:
            out.append(ch)
    return "".join(out)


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
        print(_escape(f"{name}: {key}{issue['issue']}"))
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
            if kind == b"blob" and mode in (b"100644", b"100755") and path.lower().endswith((b".md", b".markdown")):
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
    if args[:1] == ["--files-from"]:
        if len(args) != 2:
            print("usage: frontmatter_check.py [--root DIR] --files-from FILE", file=sys.stderr)
            return 2
        try:
            listed = Path(args[1]).read_bytes()
        except OSError as exc:
            print(f"frontmatter-check: cannot read the file list: {exc}", file=sys.stderr)
            return 2
        args = [n.decode("utf-8", "surrogateescape") for n in listed.split(b"\0") if n]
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
    try:
        code = main(sys.argv[1:])
    except Exception as exc:  # a pin mismatch, a missing parser, anything: could not run, never a pass
        print(f"frontmatter-check: could not run: {exc}", file=sys.stderr)
        code = 2
    sys.exit(code)
