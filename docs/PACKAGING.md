# Packaging the Document Intelligence Agent skill

## Layout

```
skill/                          <- skill source files staged into the package
  SKILL.md                      <- frontmatter (name/description) + instructions
  scripts/docint.py             <- generated single-file engine (do not edit)
  references/
    cli.md                      <- command/schema reference
    evidence-rules.md           <- evidence + citation discipline
    workflows.md                <- Q&A, compare, summarise, extract, report
    troubleshooting.md          <- error-code actions
  assets/report-template.md
LICENSE                         <- repository root MIT license, copied unchanged into the ZIP
build/
  bundle.py                     <- src/docint -> skill/scripts/docint.py
  package.py                    <- deterministic ZIP builder + validator
dist/                           <- built ZIPs (gitignored)
```

The engine source of truth remains `src/docint/` (engine version 2.0.0);
the bundle is a generated artifact (committed so the package is complete
in-repo, and test-verified byte-for-byte against a fresh regeneration).
The legacy FastAPI app (version 1.0.0, preserved separately on `main`),
tests, evaluation corpora/PDFs, caches, and workspace data are never
packaged — the builder uses an explicit allowlist and rejects unexpected
files or symlinks anywhere in `skill/`. The repository root `LICENSE` is
copied byte-for-byte into the ZIP root and hashed in `MANIFEST.sha256`.

## Build & validate

```bash
python build/bundle.py     # regenerate skill/scripts/docint.py
python build/package.py    # build + validate dist/document-intelligence-agent-skill.zip
```

Determinism: bundle output has no timestamps/host paths; ZIP entries
use a fixed timestamp (2024-01-01), fixed permissions, sorted names,
and deflate level 9. Identical inputs produce byte-identical ZIPs
(test-verified, including the in-zip `MANIFEST.sha256` over every
other entry, including `LICENSE`). Current package: 9 entries
(well under the reported 50 MB limit, which is taken from the
project owner's correspondence with Agensi and was not independently
confirmed on the public pages read during planning).

## Downloading and installing a CI-built package

Packaging (building the ZIP), installation (extracting that ZIP and
setting up its runtime), and execution (running `scripts/docint.py`)
are separate steps. The ZIP is not a Python wheel and contains no
installer; do not run `pip install` against it.

### Download from GitHub Actions

Every successful matrix job uploads one artifact named after its
matrix entry:

- `ubuntu-latest-py3.11`
- `ubuntu-latest-py3.12`
- `windows-latest-py3.11`
- `windows-latest-py3.12`

Each artifact contains both `artifact-hashes.json` and
`document-intelligence-agent-skill.zip`. Upload happens only after the
package has been built, validated, and fingerprinted. The
`Compare cross-platform packaging hashes` job checks that all four
fingerprints (and therefore the bundle and ZIP hashes) match.

Download from a successful workflow run either in the GitHub Actions
UI (**Artifacts** on the run summary) or with the GitHub CLI:

```bash
gh run download <run-id> -n ubuntu-latest-py3.11 -D ci-artifact
cd ci-artifact
```

`gh run download` extracts the artifact contents for you. A browser
download gives a container named `<artifact-name>.zip`; extract that
container first to obtain `artifact-hashes.json` and
`document-intelligence-agent-skill.zip`. Verify the inner package ZIP,
not the outer artifact container.

### Verify the archive

Compare the SHA-256 of `document-intelligence-agent-skill.zip` with
`zip_sha256` in the downloaded `artifact-hashes.json`:

```bash
# Linux/macOS
sha256sum document-intelligence-agent-skill.zip
```

```powershell
# Windows PowerShell
Get-FileHash .\document-intelligence-agent-skill.zip -Algorithm SHA256
```

The `artifact-hashes.json` file also records `bundle_sha256` and both
file sizes. Any matrix artifact may be used once its `zip_sha256`
matches; the comparison job requires all four to be byte-identical.
The package additionally contains `MANIFEST.sha256` with SHA-256
hashes for every other archive entry.

### Install (extract) and set up the runtime

Extract the package into a directory chosen for the skill (use the
directory your agent runtime expects; the package does not define a
global install path). `SKILL.md` lands at the extraction root:

```bash
unzip document-intelligence-agent-skill.zip -d ./document-intelligence-agent
cd ./document-intelligence-agent
```

```powershell
# Windows PowerShell
Expand-Archive -Path .\document-intelligence-agent-skill.zip -DestinationPath .\document-intelligence-agent
Set-Location .\document-intelligence-agent
```

Expected extracted entries are `SKILL.md`, `LICENSE`, `scripts/docint.py`,
`references/`, `assets/report-template.md`, and `MANIFEST.sha256`.

Runtime prerequisites (no legacy FastAPI app is needed):

- Python 3.11 or 3.12
- SQLite with FTS5 enabled
- `packaging>=24` (CI-validated baseline: `packaging==26.4`)
- `pypdf>=7.4.1,<8` (CI-validated baseline: `pypdf==7.4.1`)
- no other runtime dependencies; no API keys; the shipped code contains no
  network modules or calls (enforced by build-time static policy and tests,
  not an OS-level network sandbox)

Use a fresh virtual environment and install only those dependencies. Use
the exact CI-validated pins for reproducible installation:

```bash
python -m venv .venv
# Linux/macOS:
source .venv/bin/activate
# Windows PowerShell:
# .\.venv\Scripts\Activate.ps1
python -m pip install "packaging==26.4" "pypdf==7.4.1"
```

### Run a minimal smoke test

Run the bundled script unchanged from the extraction root; there is no
installed `docint` console script from this ZIP:

```bash
python scripts/docint.py doctor --selftest
python scripts/docint.py --workspace ./smoke-workspace ingest ./sample.pdf
python scripts/docint.py --workspace ./smoke-workspace list
```

`doctor --selftest` is self-contained and should exit 0 with
`"ok": true`. Replace `./sample.pdf` with a disposable text-based PDF
for the ingest/list check. All commands print one JSON envelope to
stdout and contain no network modules or calls (enforced by build-time
static policy and tests, not an OS-level network sandbox).

## License and third-party dependencies

The package is distributed under the MIT License; the repository root
`LICENSE` is included unchanged in the ZIP and hashed in
`MANIFEST.sha256`. The runtime dependencies are installed separately by
the user and are not bundled in the ZIP:

- `packaging` 26.4 - Apache-2.0 OR BSD-2-Clause
- `pypdf` 7.4.1 - BSD-3-Clause

Each dependency remains governed by its own license files.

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
Python 3.11/3.12 + `packaging` (`>=24`, CI-validated `26.4`) + `pypdf`
(`>=7.4.1,<8`, CI-validated `7.4.1`) + SQLite FTS5 — no docint package
installation — which is the most portable shape we can ship *without*
assuming Agensi runtime powers.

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
   systems must be supported (the engine is tested in CI on Ubuntu and
   Windows under Python 3.11 and 3.12; local development is on Windows)?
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

`scripts/verify_lock.py` verifies consistency between
`dependency-lock.json`, `pyproject.toml`, P1.4 runtime metadata, and the
CI install pins, and exits 3 on drift. It does not download packages and does not provide wheel-hash or
signature verification; the lock contains no
wheel hashes and is not a cryptographic supply-chain lock. For
reproducible installation, use the exact CI-validated pins
(`packaging==26.4`, `pypdf==7.4.1`); use a hash-pinned requirements file
or pip `--require-hashes` if wheel-hash verification is required.

A clean CI matrix runs Ubuntu and Windows under Python 3.11 and 3.12,
installs `packaging==26.4` and `pypdf==7.4.1`, validates the lock, runs tests, rebuilds the
bundle/ZIP, uploads the ZIP and `artifact-hashes.json` per matrix job, compares the
four fingerprint sets, and runs the evaluation smoke test.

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
- Engine remains local-only: the shipped code contains no network modules
  or network calls. This is enforced by build-time static policy and tests,
  not by an OS-level network sandbox.
