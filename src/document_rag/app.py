"""FastAPI application: PDF upload -> FAISS index -> cited Q&A over HTTP.

Run:  uvicorn document_rag.app:app --host 127.0.0.1 --port 8000
Then open http://127.0.0.1:8000 for the simple web UI.
Docs: http://127.0.0.1:8000/docs (auto-generated OpenAPI)
"""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .config import Settings
from .models import DocumentError
from .rag import RagService

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent / "static"


class AskRequest(BaseModel):
    document_id: str
    question: str = Field(min_length=1, max_length=2000)
    session_id: str | None = Field(default=None, max_length=100)
    top_k: int | None = Field(default=None, ge=1, le=50)


def create_app(service: RagService | None = None) -> FastAPI:
    settings = Settings.from_env()
    service = service or RagService(settings)
    app = FastAPI(
        title="Document Intelligence RAG",
        description="PDF question answering with FAISS retrieval and page citations.",
        version="1.0.0",
    )
    app.state.service = service
    app.state.settings = settings

    @app.get("/health")
    def health():
        return {
            "status": "ok",
            "llm": service.llm.name,
            "embedding_backend": settings.embedding_backend,
        }

    @app.post("/documents/upload")
    async def upload(file: UploadFile = File(...)):
        if not (file.filename or "").lower().endswith(".pdf"):
            raise HTTPException(422, "Only .pdf files are accepted.")
        data = await file.read()
        if len(data) > settings.max_upload_bytes:
            raise HTTPException(413, f"File exceeds {settings.max_upload_mb} MB limit.")
        try:
            result = service.ingest(data, file.filename or "document.pdf")
        except DocumentError as exc:
            raise HTTPException(422, str(exc)) from exc
        return result

    @app.post("/ask")
    def ask(req: AskRequest):
        try:
            answer = service.ask(req.document_id, req.question, req.session_id, req.top_k)
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        except DocumentError as exc:
            raise HTTPException(422, str(exc)) from exc
        except RuntimeError as exc:  # upstream LLM failure
            raise HTTPException(502, str(exc)) from exc
        return answer.as_dict()

    @app.get("/sessions/{session_id}/history")
    def history(session_id: str):
        return {"session_id": session_id, "history": service.get_history(session_id)}

    @app.get("/")
    def index():
        page = STATIC_DIR / "index.html"
        if page.exists():
            return FileResponse(page, media_type="text/html")
        return {"service": "document-intelligence-rag", "docs": "/docs"}

    return app


app = create_app()
