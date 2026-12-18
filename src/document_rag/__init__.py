"""Document Intelligence RAG: PDF ingestion, FAISS retrieval, cited answers."""

from .config import Settings
from .rag import RagService

__version__ = "1.0.0"
__all__ = ["RagService", "Settings"]
