# Agensi packaging (M4 step 1)

## Layout

```
skill/                          <- package root (the only thing that ships)
  SKILL.md                      <- frontmatter (name/description) + instructions
  scripts/docint.py             <- generated single-file engine (do not edit)
  references/
    cli.md                      <- command/schema reference
    evidence-rules.md           <- evidence + citation discipline
    workflows.md                <- Q&A, compare, summarise, extract, report
    troubleshooting.md          <- error-code actions
  assets/report-template.md
build/
  bundle.py                     <- src/docint -> skill/scripts/docint.py
  package.py                    <- deterministic ZIP builder + validator
dist/                           <- built ZIPs (gitignored)
```

The engine source of truth remains `src/docint/`; the bundle is a
generated artifact (committed so the package is complete in-repo, and
test-verified byte-for-byte against a fresh regeneration). The legacy
FastAPI app, tests, evaluation corpora/PDFs, caches, and workspace
data are never packaged — the builder uses an explicit allowlist and
rejects unexpected files or symlinks anywhere in `skill/`.

## Build & validate

```bash
python build/bundle.py     # regenerate skill/scripts/docint.py
python build/package.py    # build + validate dist/document-intelligence-agent-skill.zip
```

Determinism: bundle output has no timestamps/host paths; ZIP entries
use a fixed timestamp (2024-01-01), fixed permissions, sorted names,
and deflate level 9. Identical inputs produce byte-identical ZIPs
(test-verified, including the in-zip `MANIFEST.sha256` over every
other entry). Current package: 8 entries, ~44 KB compressed
(well under the reported 50 MB limit, which is taken from the
project owner's correspondence with Agensi and was not independently
confirmed on the public pages read during planning).

## Bundle transform (what the bundler does, and why)

`src/docint` modules are concatenated in dependency order with
intra-package imports dropped (one shared namespace; duplicate
module-global definitions fail the build unless an AST-identical
allowlisted duplicate can be safely deduplicated; definitions nested in
module-level control flow are tracked and conditional duplicates are
rejected rather than rewritten). The extraction
worker's spawn of `python -m docint.extract` is rewritten to invoke
the bundle file itself with `--docint-extract-worker`; worker IPC
remains JSON+base64 (no pickle either way). The bundle needs only
Python 3.11/3.12 + `packaging>=24` + `pypdf>=7.4.1,<8` + SQLite FTS5 — no package installation — which is the most
portable shape we can ship *without* assuming Agensi runtime powers.

## Compatibility boundary — NOT confirmed with Agensi

This package deliberately assumes nothing about Agensi's runtime.
The following were **not** verifiable from public Agensi pages during
planning and must be confirmed with Joeri Bons before submission:

1. **Script execution:** are files under `scripts/` written to a
   buyer's disk and executable (e.g. run via a shell as
   `python scripts/docint.py ...`), or fetched on demand into a temp
   file, or not delivered at all? Public docs conflict (sell page:
   "nothing is downloaded"; spec page: scripts are executables).
2. **Dependency installation:** may the skill instruct/run
   `pip install packaging pypdf`, or must the engine be stdlib-only (the bundle
   currently requires `packaging` for PEP 440 version parsing and `pypdf`)?
   Are there version limits?
3. **Runtime versions/OS:** which Python versions and operating
   systems must be supported (the engine is tested on Windows here;
   POSIX rlimit paths await Linux verification)?
4. **Delivery format:** ZIP with `SKILL.md` at the root vs a named
   folder matching `name:`? MCP on-demand vs downloadable package —
   or both? Any file-count/size/script-size limits beyond the
   reported 50 MB?
5. **Tools catalogue:** is there a hosted PDF/OCR tool a premium tier
   could use with explicit user consent? (None was found on the pages
   read; none is used.)

Until these are answered, `SKILL.md` instructs agents to run
`doctor` first, ask before installing anything, run the script
unchanged, and — if the runtime cannot execute it — to fall back to
reading documents directly under the same citation rules rather than
faking engine output.

## Dependency lock verification (M4 P1.5)

The repository uses one `dependency-lock.json` as the lock-verification
source. It does not introduce a second dependency manager. Runtime lock:
Python 3.11/3.12, `packaging==26.4` (`packaging>=24` range, used for PEP 440
version parsing), `pypdf==7.4.1`, and SQLite FTS5. Development lock:
pytest/ruff/reportlab; legacy FastAPI/FAISS dependencies remain in the
`legacy_only` section and are not runtime dependencies.

Run:

```bash
python scripts/verify_lock.py
```

The lock pins `packaging==26.4` and `pypdf==7.4.1` for the runtime and
records the matching `packaging>=24` and `pypdf>=7.4.1,<8` ranges from
pyproject/P1.4 metadata. pypdf versions are parsed with
`packaging.version.Version`; prerelease and development releases are
deliberately rejected even when numerically inside the range (supported
policy is final releases, including post-releases and local versions).
It does not claim cryptographic integrity: current hashes are consistency
checks, not package-wheel SHA-256 verification.

It compares the lock against `pyproject.toml` and P1.4 runtime metadata,
rejects drift and exits 3 on inconsistency. It is a consistency check;
it does not claim cryptographic package integrity unless package
hashes/signatures are supplied and verified by pip or the platform.

A clean CI matrix runs Ubuntu and Windows under Python 3.11 and 3.12,
installs `packaging==26.4` and `pypdf==7.4.1`, validates the lock, runs tests, rebuilds the
bundle/ZIP, and runs the evaluation smoke test.

## Security posture of the package

- Allowlist-only packaging; symlink/traversal rejection in builder
  and validator; unexpected files fail the build. The ZIP validator
  requires the physical archive to end exactly at its EOCD (including
  any declared ZIP comment), rejecting appended ordinary or secret-shaped
  trailing data; it streams SHA-256 and enforces physical/declared/actual
  size limits before and during payload reads.
- Bundle passes the same AST policy as the source (stdlib + packaging +
  pypdf only; `subprocess.run` argv-list only in the extraction worker;
  no pickle/eval/shell/network imports). The AST gate blocks the explicitly
  covered dangerous access patterns, including `getattr`/`__dict__`/
  subscript access to forbidden builtins, `os`, and `subprocess` APIs.
  Reflection through mechanisms such as `vars`, `__getattribute__`,
  `sys.modules`, and `globals` may bypass static checks. This is a
  build-time source policy, not a runtime security boundary or complete
  Python sandbox.
- The builder and ZIP validator scan final payload bytes for a small,
  conservative set of common credential signatures (private-key markers,
  AWS access-key IDs, and recognizable GitHub/Slack/OpenAI-style tokens).
  Diagnostics report pattern labels and file names only; matched values
  are never printed. This is defense in depth, not a secret-detection
  guarantee: unknown, encoded, or otherwise unrecognized formats may be
  missed, and documentation examples may produce false positives. Review
  flagged content rather than weakening the scan silently.
- The explicit package allowlist excludes workspace data and evaluation
  PDFs; the secret scan supplements, but does not replace, that boundary
  or manual review.
- Engine remains local-only: no network calls at runtime.
