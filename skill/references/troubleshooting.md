# Troubleshooting / error handling

Run `python scripts/docint.py doctor --selftest` first for almost
every failure. Exit codes: 0 ok · 2 bad arguments · 3 data/user
error · 4 environment · 5 internal. The JSON `error.code` is stable;
`message`/`hint` explain the fix.

| Code | Meaning | Action |
|---|---|---|
| `PYTHON_UNSUPPORTED` | Python outside the tested 3.11/3.12 range | Use Python 3.11 or 3.12; re-run `doctor` |
| `INVALID_ARGUMENT` | bad flags/IDs/JSON/schema (exit 2) | Fix the argument; IDs are 16 lowercase hex; check `references/cli.md` |
| `FILE_NOT_FOUND` | input path does not exist | Re-check the path (relative paths resolve against your cwd) |
| `NOT_A_PDF` | no `%PDF-` header near file start, or path is a directory | Confirm it is a real PDF file, not HTML/text/a folder |
| `EMPTY_PDF` | no extractable text on any page | Likely scanned — needs OCR upstream; there is no OCR in the engine |
| `SCANNED_PDF` | pages exist but almost no embedded text | Ask the user to OCR (e.g. Tesseract) or supply a text-based PDF |
| `ENCRYPTED_PDF` | password-protected | Ask the user to decrypt/remove the password first |
| `MALFORMED_PDF` | parse failure / truncated file | Re-export or re-download the PDF; try another copy |
| `FILE_TOO_LARGE` / `TOO_MANY_PAGES` | exceeds engine caps (50 MB / 2000 pages by default) | Split the document or ask for a smaller excerpt |
| `EXTRACTION_TIMEOUT` | worker exceeded its time budget | Retry once; if persistent, the PDF is pathological — try a smaller excerpt |
| `UNSAFE_PATH` | symlink input (without `--follow-symlinks`), special file, or `--out` outside cwd/workspace | Pass `--follow-symlinks` only for inputs you trust; keep outputs inside the project/workspace |
| `UNKNOWN_DOC` | document ID not in this workspace | `list` to see current IDs; note workspaces do not share indexes |
| `WORKSPACE_ERROR` | corrupt/unreadable workspace DB, root/home/symlink workspace refused | Run `doctor`; use a fresh `--workspace` dir or `purge --all` on a healthy workspace (corrupt DBs cannot be purged — start a new workspace and re-ingest) |
| `SCHEMA_MISMATCH` | workspace created by an incompatible engine version | Start a fresh workspace and re-ingest |
| `DEPENDENCY_MISSING` | `packaging` or `pypdf` missing or incompatible | Ask the user: `pip install "packaging==26.4" "pypdf==7.4.1"` (CI-validated pins; declared ranges are `packaging>=24`, `pypdf>=7.4.1,<8`), then re-run `doctor` |
| `FTS5_UNAVAILABLE` | this Python's SQLite lacks FTS5 | Use a Python 3.11 or 3.12 build linked to SQLite with FTS5 (doctor reports the SQLite version) |
| `CITATION_UNVERIFIED` | one or more quotes failed verification (exit 3, details in `data`) | Fix page/quote per `correct_page`/status, downgrade the claim, or move it to gaps; `--allow-unverified` only for drafts |

Notes:

- Partial `ingest`/`remove` failures still return per-item results in
  `data` with exit 3 — process the successes, report the failures by name.
- `doctor` exit 4 with `data.checks` shows exactly which check failed;
  envelope `ok` mirrors health for this command.
- Search with no hits is **not** an error (exit 0, evidence `none`).
- If the runtime cannot execute the script or install `packaging`/`pypdf`, do not
  fake engine output: tell the user, and apply the same citation
  discipline manually to documents you read directly.
