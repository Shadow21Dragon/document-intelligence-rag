"""`python -m document_rag` — print config summary (server: uvicorn ...)."""

from .config import Settings


def main() -> None:
    s = Settings.from_env()
    print(
        f"embedding_backend={s.embedding_backend} llm={'remote' if s.llm_api_key else 'extractive-offline'} "
        f"model={s.llm_model} chunk_words={s.chunk_words} top_k={s.top_k}"
    )
    print("Start the server with: uvicorn document_rag.app:app --port 8000")


if __name__ == "__main__":
    main()
