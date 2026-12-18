"""Configuration from environment variables (12-factor style).

No secrets are ever hard-coded: LLM keys come from the environment only.
Defaults deliberately work fully offline (TF-IDF embeddings + an extractive
answerer) so the app and its tests run with zero API keys and zero cost.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, fields
from pathlib import Path


def _env_bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    return default if v is None else v.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    data_dir: str = "data"
    max_upload_mb: int = 25
    chunk_words: int = 250  # words per chunk
    chunk_overlap_words: int = 50  # words shared between consecutive chunks
    top_k: int = 5  # retrieved chunks per question (default)
    min_page_chars: int = 20  # below this a page is treated as (near-)empty

    # Embeddings: "tfidf" (offline, default) | "sentence-transformers"
    embedding_backend: str = "tfidf"
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"

    # LLM: if LLM_API_KEY is unset, an offline extractive answerer is used.
    # Any OpenAI-compatible endpoint works (OpenAI, Groq, OpenRouter, LM Studio...).
    llm_api_key: str = ""
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4o-mini"
    llm_timeout_s: float = 60.0

    history_max_turns: int = 20

    def validate(self) -> Settings:
        if self.max_upload_mb <= 0:
            raise ValueError("max_upload_mb must be > 0")
        if self.chunk_words <= 0:
            raise ValueError("chunk_words must be > 0")
        if not 0 <= self.chunk_overlap_words < self.chunk_words:
            raise ValueError("chunk_overlap_words must be in [0, chunk_words)")
        if self.top_k <= 0:
            raise ValueError("top_k must be > 0")
        if self.embedding_backend not in {"tfidf", "sentence-transformers"}:
            raise ValueError(f"Unknown embedding_backend: {self.embedding_backend}")
        return self

    @property
    def data_path(self) -> Path:
        return Path(self.data_dir)

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @classmethod
    def from_env(cls) -> Settings:
        known = {f.name for f in fields(cls)}
        values: dict[str, object] = {}
        env_names = {
            "data_dir": "DATA_DIR",
            "max_upload_mb": "MAX_UPLOAD_MB",
            "chunk_words": "CHUNK_WORDS",
            "chunk_overlap_words": "CHUNK_OVERLAP_WORDS",
            "top_k": "TOP_K",
            "embedding_backend": "EMBEDDING_BACKEND",
            "embedding_model": "EMBEDDING_MODEL",
            "llm_api_key": "LLM_API_KEY",
            "llm_base_url": "LLM_BASE_URL",
            "llm_model": "LLM_MODEL",
        }
        int_fields = {
            "max_upload_mb",
            "chunk_words",
            "chunk_overlap_words",
            "top_k",
            "history_max_turns",
            "min_page_chars",
        }
        for attr, env in env_names.items():
            if attr not in known:
                continue
            raw = os.getenv(env)
            if raw is None or raw == "":
                continue
            values[attr] = int(raw) if attr in int_fields else raw
        # OpenAI's own env name is a common alternative people already have set.
        if not values.get("llm_api_key") and os.getenv("OPENAI_API_KEY"):
            values["llm_api_key"] = os.environ["OPENAI_API_KEY"]
        s = cls(**values)
        _ = _env_bool  # kept for future boolean flags; see validate()
        return s.validate()
