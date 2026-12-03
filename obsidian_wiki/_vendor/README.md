# Vendored: PyYAML 6.0.3 (pure Python), MIT license (PyYAML-LICENSE)

Source: the `pyyaml-6.0.3` package from the Anaconda main channel
(`repo.anaconda.com/pkgs/main/osx-arm64/pyyaml-6.0.3-py314h091b9d3_0.conda`); the 16 vendored `.py` files
match that install's `RECORD` sha256 entries (checked 2026-12-02). `cyaml.py` is omitted on purpose, so
the pure-Python parser is always the one used.

**One fork patch** (2026-12-02), in `scanner.py` `scan_plain`: a `?` no longer ends a plain scalar inside a
flow collection (`sources: [https://x.y/z?q=1]`, `[What is X?]`). That restriction is YAML 1.1; YAML 1.2,
which Obsidian's parser follows, allows it. Marked `# fork patch` in the file; the manifest pins the
patched bytes, so `scanner.py` no longer matches upstream's RECORD entry on purpose. The source was scanned before vendoring: stdlib imports
only; the one `__import__` is in the unsafe constructors, which `SafeLoader` never reaches.

Used only by `obsidian_wiki/frontmatter_check.py`, only through `SafeLoader`, loaded under a private
module name so it never shadows or is shadowed by an installed `yaml`. The checker embeds a sha256
manifest of these files and refuses to run (exit 2) on any mismatch, so pinning the checker pins the
parser. To upgrade: replace the files, update `_VENDOR_MANIFEST` in `frontmatter_check.py`, re-run the
calibration tests, and re-run `scripts/install-vault-hooks.sh` on each machine.
