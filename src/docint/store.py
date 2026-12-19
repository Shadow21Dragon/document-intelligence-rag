"""Persistent SQLite workspace storage (M1 step 3).

One SQLite database per workspace holds every document in a shared schema:

- ``documents`` keyed by a 16-hex content-hash ID (SHA-256 prefix), so
  re-ingesting identical bytes is idempotent;
- ``pages`` (cleaned per-page text + labels) for later passage retrieval;
- ``chunks`` (page-aware chunks, FK-cascaded) indexed by an FTS5 virtual
  table (porter unicode61) kept in sync by triggers — this shared FTS5
  index is the BM25 lexical-retrieval substrate for the search milestone;
- ``collections`` / ``document_collections`` membership;
- ``meta`` with a schema version, checked on every open.

Safety properties: all values are bound as SQL parameters (the only
f-string SQL interpolation is the closed table-name set in ``counts``);
a corrupt database or an unsupported schema version fails with a clean
``DocintError`` instead of a stack trace; ``purge`` only ever deletes
rows from tables this module owns. No pickle anywhere.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .chunk import Chunk
from .errors import DocintError, ErrorCode
from .safety import validate_collection, validate_doc_id

SCHEMA_VERSION = 1
DB_FILENAME = "docint.db"

_DDL = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS collections (name TEXT PRIMARY KEY, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS documents (
    doc_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    sha256 TEXT NOT NULL UNIQUE,
    size_bytes INTEGER NOT NULL,
    page_count INTEGER NOT NULL,
    chunk_count INTEGER NOT NULL,
    warnings_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS document_collections (
    doc_id TEXT NOT NULL REFERENCES documents(doc_id) ON DELETE CASCADE,
    collection TEXT NOT NULL REFERENCES collections(name) ON DELETE CASCADE,
    added_at TEXT NOT NULL,
    PRIMARY KEY (doc_id, collection)
);
CREATE TABLE IF NOT EXISTS pages (
    doc_id TEXT NOT NULL REFERENCES documents(doc_id) ON DELETE CASCADE,
    page INTEGER NOT NULL,
    page_label TEXT NOT NULL,
    text TEXT NOT NULL,
    PRIMARY KEY (doc_id, page)
);
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES documents(doc_id) ON DELETE CASCADE,
    chunk_id TEXT NOT NULL,
    page INTEGER NOT NULL,
    chunk_index INTEGER NOT NULL,
    text TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts
    USING fts5(text, content='chunks', content_rowid='id', tokenize='porter unicode61');
CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
    INSERT INTO chunks_fts(rowid, text) VALUES (NEW.id, NEW.text);
END;
CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
    INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES ('delete', OLD.id, OLD.text);
END;
CREATE TRIGGER IF NOT EXISTS chunks_au AFTER UPDATE ON chunks BEGIN
    INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES ('delete', OLD.id, OLD.text);
    INSERT INTO chunks_fts(rowid, text) VALUES (NEW.id, NEW.text);
END;
"""


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def _workspace_error(message: str, hint: str | None = None) -> DocintError:
    return DocintError(ErrorCode.WORKSPACE_ERROR, message, hint=hint)


class Workspace:
    """An open workspace database. Use as a context manager."""

    def __init__(self, root: Path, conn: sqlite3.Connection) -> None:
        self.root = root
        self.db_path = root / DB_FILENAME
        self._conn = conn

    # -- lifecycle -----------------------------------------------------------

    @classmethod
    def open(cls, root: Path) -> Workspace:
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        ignore = root / ".gitignore"
        if not ignore.exists():
            ignore.write_text("*\n", encoding="utf-8")
        conn = sqlite3.connect(str(root / DB_FILENAME))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            conn.execute("PRAGMA journal_mode = WAL")
        except sqlite3.DatabaseError:
            pass  # integrity check below reports corruption properly
        workspace = cls(root, conn)
        try:
            workspace._check_integrity()
            workspace._initialise_schema()
        except BaseException:
            conn.close()
            raise
        return workspace

    def close(self) -> None:
        self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _check_integrity(self) -> None:
        try:
            rows = self._conn.execute("PRAGMA integrity_check").fetchall()
        except sqlite3.DatabaseError:
            raise _workspace_error(
                "Workspace database is corrupt or not a database.",
                hint="Remove the workspace directory or run purge from a fresh workspace.",
            ) from None
        if [tuple(row) for row in rows] != [("ok",)]:
            raise _workspace_error("Workspace database failed its integrity check.")

    def _initialise_schema(self) -> None:
        try:
            self._conn.executescript(_DDL)
            row = self._conn.execute(
                "SELECT value FROM meta WHERE key = 'schema_version'"
            ).fetchone()
            if row is None:
                self._conn.execute(
                    "INSERT INTO meta(key, value) VALUES ('schema_version', ?)",
                    (str(SCHEMA_VERSION),),
                )
                self._conn.commit()
            elif row["value"] != str(SCHEMA_VERSION):
                raise DocintError(
                    ErrorCode.SCHEMA_MISMATCH,
                    f"Unsupported workspace schema version {row['value']!r} (expected {SCHEMA_VERSION}).",
                    hint="Use a workspace created by this version, or purge and re-ingest.",
                )
        except sqlite3.OperationalError as exc:
            if "fts5" in str(exc).lower():
                raise DocintError(
                    ErrorCode.FTS5_UNAVAILABLE,
                    "This SQLite build has no FTS5 support.",
                    hint="Use a Python build whose SQLite includes FTS5 (doctor reports details).",
                ) from None
            raise _workspace_error(f"Could not initialise workspace database: {exc}") from None
        except sqlite3.DatabaseError:
            raise _workspace_error(
                "Workspace database is corrupt or not a database.",
                hint="Remove the workspace directory or run purge from a fresh workspace.",
            ) from None

    # -- writes --------------------------------------------------------------

    def add_document(
        self,
        *,
        doc_id: str,
        name: str,
        sha256: str,
        size_bytes: int,
        pages: list[tuple[int, str, str]],
        chunks: list[Chunk],
        collection: str,
        warnings: list[str] | None = None,
    ) -> bool:
        """Insert a document atomically. Returns True if newly created.

        Re-adding identical content (same SHA-256) inserts only the new
        collection membership and returns False (idempotent ingest).
        ``pages`` is a list of ``(page_number, page_label, cleaned_text)``.
        """
        validate_doc_id(doc_id)
        validate_collection(collection)
        now = _utcnow()
        with self._conn:  # single transaction: commit or roll back as a whole
            self._conn.execute(
                "INSERT OR IGNORE INTO collections(name, created_at) VALUES (?, ?)",
                (collection, now),
            )
            existing = self._conn.execute(
                "SELECT doc_id FROM documents WHERE sha256 = ?", (sha256,)
            ).fetchone()
            if existing is not None:
                self._conn.execute(
                    "INSERT OR IGNORE INTO document_collections(doc_id, collection, added_at)"
                    " VALUES (?, ?, ?)",
                    (existing["doc_id"], collection, now),
                )
                return False
            self._conn.execute(
                "INSERT INTO documents(doc_id, name, sha256, size_bytes, page_count,"
                " chunk_count, warnings_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    doc_id,
                    name,
                    sha256,
                    size_bytes,
                    len(pages),
                    len(chunks),
                    json.dumps(list(warnings or [])),
                    now,
                ),
            )
            self._conn.execute(
                "INSERT INTO document_collections(doc_id, collection, added_at) VALUES (?, ?, ?)",
                (doc_id, collection, now),
            )
            self._conn.executemany(
                "INSERT INTO pages(doc_id, page, page_label, text) VALUES (?, ?, ?, ?)",
                [(doc_id, page_no, label, text) for page_no, label, text in pages],
            )
            self._conn.executemany(
                "INSERT INTO chunks(doc_id, chunk_id, page, chunk_index, text)"
                " VALUES (?, ?, ?, ?, ?)",
                [(doc_id, c.chunk_id, c.page, c.index_on_page, c.text) for c in chunks],
            )
        return True

    def remove_document(self, doc_id: str) -> bool:
        validate_doc_id(doc_id)
        with self._conn:
            cursor = self._conn.execute("DELETE FROM documents WHERE doc_id = ?", (doc_id,))
        return cursor.rowcount > 0

    def purge(self) -> dict:
        """Delete every document, page, chunk and membership (schema kept)."""
        before = self.counts()
        with self._conn:
            self._conn.execute("DELETE FROM document_collections")
            self._conn.execute("DELETE FROM pages")
            self._conn.execute("DELETE FROM chunks")
            self._conn.execute("DELETE FROM documents")
            self._conn.execute("DELETE FROM collections")
        return before

    # -- reads ---------------------------------------------------------------

    def counts(self) -> dict:
        result = {}
        for t, key in (
            ("documents", "documents"),
            ("chunks", "chunks"),
            ("collections", "collections"),
        ):
            # Closed set of fixed table names only -- never user input.
            row = self._conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()
            result[key] = int(row[0])
        return result

    def list_documents(self, collection: str | None = None) -> list[dict]:
        if collection is not None:
            validate_collection(collection)
            rows = self._conn.execute(
                "SELECT d.* FROM documents d"
                " JOIN document_collections dc ON dc.doc_id = d.doc_id"
                " WHERE dc.collection = ? ORDER BY d.created_at, d.doc_id",
                (collection,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM documents ORDER BY created_at, doc_id"
            ).fetchall()
        documents = []
        for row in rows:
            member_of = self._conn.execute(
                "SELECT collection FROM document_collections WHERE doc_id = ? ORDER BY collection",
                (row["doc_id"],),
            ).fetchall()
            documents.append(
                {
                    "doc_id": row["doc_id"],
                    "name": row["name"],
                    "sha256": row["sha256"],
                    "size_bytes": row["size_bytes"],
                    "page_count": row["page_count"],
                    "chunk_count": row["chunk_count"],
                    "warnings": json.loads(row["warnings_json"]),
                    "created_at": row["created_at"],
                    "collections": [m["collection"] for m in member_of],
                }
            )
        return documents

    def get_document(self, doc_id: str) -> dict:
        validate_doc_id(doc_id)
        for doc in self.list_documents():
            if doc["doc_id"] == doc_id:
                return doc
        raise DocintError(ErrorCode.UNKNOWN_DOC, f"Unknown document id: {doc_id}")

    def get_pages(self, doc_id: str) -> list[dict]:
        """Per-page cleaned text in page order (used by passage retrieval)."""
        self.get_document(doc_id)
        rows = self._conn.execute(
            "SELECT page, page_label, text FROM pages WHERE doc_id = ? ORDER BY page",
            (doc_id,),
        ).fetchall()
        return [
            {"page": row["page"], "page_label": row["page_label"], "text": row["text"]}
            for row in rows
        ]

    def fts_count(self, term: str) -> int:
        """Count chunks whose FTS index matches a single sanitised term."""
        tokens = re.findall(r"[A-Za-z0-9]+", term)
        if not tokens:
            return 0
        quoted = '"' + " ".join(tokens).replace('"', '""') + '"'
        row = self._conn.execute(
            "SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH ?", (quoted,)
        ).fetchone()
        return int(row[0])

    # -- BM25 lexical search support (M2) ------------------------------------
    # All filters are bound parameters; the only dynamically built SQL text
    # is fixed join/clause fragments and "?" placeholder counts.

    def _scope(self, collection, doc_ids):
        joins = ""
        clauses: list[str] = []
        params: list = []
        if collection is not None:
            joins += " JOIN document_collections dc ON dc.doc_id = c.doc_id"
            clauses.append("dc.collection = ?")
            params.append(collection)
        if doc_ids:
            placeholders = ", ".join(["?"] * len(doc_ids))
            clauses.append("c.doc_id IN (" + placeholders + ")")
            params.extend(doc_ids)
        return joins, clauses, params

    def search_fts(self, match_query, limit, collection=None, doc_ids=None):
        """BM25-ranked chunk hits for a sanitised FTS5 MATCH expression.

        ``bm25(chunks_fts)`` ranks ascending (smaller is a better lexical
        match); ties break on chunk id so ordering is deterministic.
        """
        joins, clauses, params = self._scope(collection, doc_ids)
        where = " AND ".join(["chunks_fts MATCH ?"] + clauses)
        sql = (
            "SELECT c.id AS rowid, c.doc_id AS doc_id, d.name AS doc_name,"
            " c.chunk_id AS chunk_id, c.page AS page, p.page_label AS page_label,"
            " c.chunk_index AS chunk_index, c.text AS text, bm25(chunks_fts) AS score"
            " FROM chunks_fts"
            " JOIN chunks c ON c.id = chunks_fts.rowid"
            " JOIN documents d ON d.doc_id = c.doc_id"
            " JOIN pages p ON p.doc_id = c.doc_id AND p.page = c.page"
            + joins
            + " WHERE "
            + where
            + " ORDER BY score ASC, c.id ASC LIMIT ?"
        )
        rows = self._conn.execute(sql, [match_query, *params, limit]).fetchall()
        return [dict(row) for row in rows]

    def chunk_total(self, collection=None, doc_ids=None) -> int:
        joins, clauses, params = self._scope(collection, doc_ids)
        sql = "SELECT COUNT(*) FROM chunks c" + joins
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        return int(self._conn.execute(sql, params).fetchone()[0])

    def term_df(self, term, collection=None, doc_ids=None) -> int:
        """Document frequency of one term within the scoped chunks."""
        joins, clauses, params = self._scope(collection, doc_ids)
        quoted = '"' + term.replace('"', '""') + '"'
        where = " AND ".join(["chunks_fts MATCH ?"] + clauses)
        sql = (
            "SELECT COUNT(*) FROM chunks_fts"
            " JOIN chunks c ON c.id = chunks_fts.rowid" + joins + " WHERE " + where
        )
        return int(self._conn.execute(sql, [quoted, *params]).fetchone()[0])

    def chunk_matches_term(self, rowid: int, term: str) -> bool:
        quoted = '"' + term.replace('"', '""') + '"'
        row = self._conn.execute(
            "SELECT 1 FROM chunks_fts WHERE rowid = ? AND chunks_fts MATCH ?",
            (rowid, quoted),
        ).fetchone()
        return row is not None

    def integrity_report(self) -> dict:
        return {
            "integrity": "ok",
            "schema_version": SCHEMA_VERSION,
            "counts": self.counts(),
        }
