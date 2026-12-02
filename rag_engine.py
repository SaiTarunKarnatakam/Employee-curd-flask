import os
from langchain_huggingface import HuggingFaceEmbeddings
from langchain_chroma import Chroma
from langchain_core.documents import Document

# Initialize local HuggingFace embeddings (runs locally, zero API cost)
EMBEDDING_MODEL = HuggingFaceEmbeddings(model_name="all-MiniLM-L6-v2")
DEFAULT_VECTOR_DIR = "./chroma_faq_db"

def get_vector_store(persist_directory=DEFAULT_VECTOR_DIR):
    return Chroma(
        collection_name="company_faqs",
        embedding_function=EMBEDDING_MODEL,
        persist_directory=persist_directory,
        collection_metadata={"hnsw:space": "cosine"}
    )

def sync_faq_to_vector_db(faq_id, question, answer, category, persist_directory=DEFAULT_VECTOR_DIR):
    """Creates or updates a vector document whenever an FAQ is added or edited."""
    vector_store = get_vector_store(persist_directory)
    doc_id = f"faq_{faq_id}"
    
    # Remove old vector if updating an existing entry
    try:
        vector_store.delete(ids=[doc_id])
    except Exception:
        pass

    content = f"Category: {category}\nQuestion: {question}\nAnswer: {answer}"
    doc = Document(
        page_content=content,
        metadata={
            "faq_id": int(faq_id),
            "question": question,
            "answer": answer,
            "category": category
        }
    )
    vector_store.add_documents(documents=[doc], ids=[doc_id])

def delete_faq_from_vector_db(faq_id, persist_directory=DEFAULT_VECTOR_DIR):
    """Removes outdated FAQ entry from the vector index."""
    vector_store = get_vector_store(persist_directory)
    try:
        vector_store.delete(ids=[f"faq_{faq_id}"])
    except Exception:
        pass

def query_faq_assistant(user_query, k=2, persist_directory=DEFAULT_VECTOR_DIR):
    """Performs semantic similarity search and synthesizes a grounded response."""
    vector_store = get_vector_store(persist_directory)
    
    # Retrieve top matching documents with relevance scores
    results = vector_store.similarity_search_with_relevance_scores(user_query, k=k)
    
    # Filter out low-confidence matches (threshold 0.25)
    valid_matches = [(doc, score) for doc, score in results if score >= 0.25]
    
    if not valid_matches:
        return {
            "answer": "I couldn't find an exact match in the company knowledge base for that question. Please check with HR or IT directly.",
            "sources": []
        }

    top_doc, top_score = valid_matches[0]
    sources = []
    for doc, score in valid_matches:
        sources.append({
            "faq_id": doc.metadata.get("faq_id"),
            "category": doc.metadata.get("category"),
            "question": doc.metadata.get("question"),
            "answer": doc.metadata.get("answer"),
            "confidence": round(score * 100, 1)
        })

    # Grounded synthesis response
    synthesized_answer = (
        f"Based on our **{top_doc.metadata.get('category')}** policy "
        f"(Match Confidence: {round(top_score * 100, 1)}%):\n\n"
        f"{top_doc.metadata.get('answer')}"
    )

    return {
        "answer": synthesized_answer,
        "sources": sources
    }