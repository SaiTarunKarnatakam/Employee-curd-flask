import os
import math
import chromadb
from chromadb.utils import embedding_functions

try:
    from google import genai
except ImportError:
    genai = None

_EMBED_FN = embedding_functions.SentenceTransformerEmbeddingFunction(
    model_name="all-MiniLM-L6-v2"
)

_CLIENTS = {}

def _get_collection(persist_directory="./chroma_faq_db"):
    abs_dir = os.path.abspath(persist_directory)
    os.makedirs(abs_dir, exist_ok=True)
    sqlite_file = os.path.join(abs_dir, "chroma.sqlite3")

    # If the directory was wiped between unit tests, clear the stale client handle
    if abs_dir in _CLIENTS and not os.path.exists(sqlite_file):
        try:
            _CLIENTS[abs_dir].clear_system_cache()
        except Exception:
            pass
        _CLIENTS.pop(abs_dir, None)

    if abs_dir not in _CLIENTS:
        _CLIENTS[abs_dir] = chromadb.PersistentClient(path=abs_dir)

    return _CLIENTS[abs_dir].get_or_create_collection(
        name="enterprise_faqs",
        embedding_function=_EMBED_FN
    )

def sync_faq_to_vector_db(faq_id, question, answer, category, persist_directory="./chroma_faq_db"):
    collection = _get_collection(persist_directory)
    doc_text = f"[{category}] Q: {question}\nA: {answer}"
    try:
        collection.upsert(
            ids=[f"faq_{faq_id}"],
            documents=[doc_text],
            metadatas=[{
                "faq_id": int(faq_id),
                "category": category,
                "question": question,
                "answer": answer
            }]
        )
    except Exception:
        # Retry once with a fresh client if a test recreated the folder
        abs_dir = os.path.abspath(persist_directory)
        _CLIENTS.pop(abs_dir, None)
        collection = _get_collection(persist_directory)
        collection.upsert(
            ids=[f"faq_{faq_id}"],
            documents=[doc_text],
            metadatas=[{
                "faq_id": int(faq_id),
                "category": category,
                "question": question,
                "answer": answer
            }]
        )

def delete_faq_from_vector_db(faq_id, persist_directory="./chroma_faq_db"):
    collection = _get_collection(persist_directory)
    try:
        collection.delete(ids=[f"faq_{faq_id}"])
    except Exception:
        pass

def _synthesize_with_gemini(user_query, context_blocks):
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key or genai is None or not context_blocks:
        return None
    try:
        client = genai.Client(api_key=api_key)
        joined_context = "\n\n".join(context_blocks)
        prompt = (
            "You are the Enterprise Employee Portal AI Assistant. Answer the employee's question "
            "concisely and accurately using ONLY the verified company policy excerpts below. "
            "If the excerpts do not contain the answer, say so clearly and suggest raising an IT/HR ticket.\n\n"
            f"VERIFIED POLICY CONTEXT:\n{joined_context}\n\n"
            f"EMPLOYEE QUESTION: {user_query}"
        )
        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt
        )
        return (response.text or "").strip() or None
    except Exception as e:
        print(f"[RAG GEMINI FALLBACK] {e}")
        return None

def query_faq_assistant(user_query, persist_directory="./chroma_faq_db", top_k=3):
    collection = _get_collection(persist_directory)
    count = collection.count()
    if count == 0:
        return {
            "answer": "No policy entries are currently indexed in the knowledge base.",
            "sources": [],
            "mode": "empty"
        }

    results = collection.query(
        query_texts=[user_query],
        n_results=min(top_k, count)
    )

    metadatas = (results.get("metadatas") or [[]])[0]
    distances = (results.get("distances") or [[]])[0]

    sources = []
    context_blocks = []
    for meta, dist in zip(metadatas, distances):
        similarity = max(0.0, round((1.0 - float(dist)) * 100, 1))
        sources.append({
            "id": meta.get("faq_id"),
            "category": meta.get("category"),
            "question": meta.get("question"),
            "answer": meta.get("answer"),
            "confidence": similarity
        })
        context_blocks.append(f"[{meta.get('category')}] {meta.get('question')}: {meta.get('answer')}")

    synthesized = _synthesize_with_gemini(user_query, context_blocks)
    if synthesized:
        return {
            "answer": synthesized,
            "sources": sources,
            "mode": "gemini-rag"
        }

    best = sources[0]
    return {
        "answer": f"{best['answer']} (Matched Policy: {best['category']} — '{best['question']}')",
        "sources": sources,
        "mode": "semantic-retrieval"
    }

def rank_best_assignee(task_text, candidates):
    if not candidates:
        return None

    texts = [task_text] + [
        f"{c['username']} {c['department']} {c.get('role_title', 'Employee')}" for c in candidates
    ]
    vectors = _EMBED_FN(texts)
    task_vec = vectors[0]

    def cosine_sim(v1, v2):
        dot = sum(a * b for a, b in zip(v1, v2))
        n1 = math.sqrt(sum(a * a for a in v1)) or 1.0
        n2 = math.sqrt(sum(b * b for b in v2)) or 1.0
        return dot / (n1 * n2)

    scored = []
    for idx, c in enumerate(candidates):
        sim = cosine_sim(task_vec, vectors[idx + 1])
        workload_penalty = c.get("active_tasks", 0) * 0.08
        final_score = round((sim - workload_penalty) * 100, 1)
        scored.append({
            **c,
            "semantic_match": round(sim * 100, 1),
            "final_score": final_score
        })

    scored.sort(key=lambda x: x["final_score"], reverse=True)
    return scored[0]