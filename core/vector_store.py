import os
import uuid
from langchain_chroma import Chroma
from langchain_community.embeddings import HuggingFaceEmbeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter
from langchain_core.documents import Document

CHROMA_DIR = "vector_db"
COLLECTION_NAME = "meeting_transcript"
EMBEDDING_MODEL = "all-MiniLM-L6-v2"


def get_embeddings():
    return HuggingFaceEmbeddings(
        model_name=EMBEDDING_MODEL,
        model_kwargs={"device": "cpu"},
    )


def build_vector_store(
    transcript: str,
    collection_name: str | None = None,
) -> Chroma:
    print("Building vector Store")

    splitter = RecursiveCharacterTextSplitter(
        chunk_size=500,
        chunk_overlap=50,
    )
    chunks = splitter.split_text(transcript)
    if not chunks:
        raise ValueError("Cannot build vector store from an empty transcript.")

    docs = [
        Document(page_content=chunk, metadata={"chunk_index": i})
        for i, chunk in enumerate(chunks)
    ]

    embeddings = get_embeddings()
    target_collection = collection_name or f"{COLLECTION_NAME}_{uuid.uuid4().hex[:12]}"

    if collection_name is not None:
        existing = Chroma(
            collection_name=target_collection,
            embedding_function=embeddings,
            persist_directory=CHROMA_DIR,
        )
        if existing._collection.count() > 0:
            existing.delete_collection()

    vector_store = Chroma.from_documents(
        documents=docs,
        embedding=embeddings,
        collection_name=target_collection,
        persist_directory=CHROMA_DIR,
    )

    return vector_store


def load_vector_store(collection_name: str = COLLECTION_NAME) -> Chroma:
    embeddings = get_embeddings()
    vector_store = Chroma(
        collection_name=collection_name,
        embedding_function=embeddings,
        persist_directory=CHROMA_DIR,
    )

    return vector_store


def get_retriever(vector_store: Chroma, k: int = 4):
    return vector_store.as_retriever(
        search_type="similarity",
        search_kwargs={"k": k},
    )