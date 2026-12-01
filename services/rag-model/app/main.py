"""Local BGE-M3 embedding and BGE reranker service for RAG."""

from contextlib import asynccontextmanager
from threading import Lock
import os
from pathlib import Path

import torch
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field


MODEL_NAME = os.getenv("BGE_M3_MODEL", "BAAI/bge-m3")
RERANKER_NAME = os.getenv("BGE_RERANKER_MODEL", "BAAI/bge-reranker-v2-m3")
MODEL_REVISION = "unresolved"
MAX_TEXTS = int(os.getenv("RAG_MODEL_MAX_TEXTS", "32"))
MAX_TEXT_CHARS = int(os.getenv("RAG_MODEL_MAX_TEXT_CHARS", "50000"))
RERANK_BATCH_SIZE = int(os.getenv("RAG_RERANK_BATCH_SIZE", "4"))
# Torch defaults to one intra-op thread per CPU, so a single rerank can occupy
# every core and starve Milvus, the worker and the Ollama process. Keep the
# inference pool small and explicitly sized; the container CPU quota is aligned
# with this value in docker-compose.yml.
MODEL_THREADS = max(1, int(os.getenv("RAG_MODEL_THREADS", "4")))
torch.set_num_threads(MODEL_THREADS)
torch.set_num_interop_threads(1)
model_state = {"embedder": None, "reranker": None, "ready": False, "error": ""}
model_lock = Lock()


class EmbedRequest(BaseModel):
    texts: list[str] = Field(min_length=1, max_length=MAX_TEXTS)


class RerankRequest(BaseModel):
    query: str = Field(min_length=1, max_length=MAX_TEXT_CHARS)
    documents: list[str] = Field(min_length=1, max_length=MAX_TEXTS)


def _cached_model_revision(model_name: str) -> str:
    """Return the cached Hugging Face commit hash when it is available."""
    if "/" not in model_name:
        return "unresolved"
    cache = Path(os.getenv("HF_HOME", str(Path.home() / ".cache/huggingface")))
    repository = cache / "hub" / f"models--{model_name.replace('/', '--')}"
    ref = repository / "refs" / "main"
    try:
        revision = ref.read_text(encoding="utf-8").strip()
    except OSError:
        return "unresolved"
    return revision if (repository / "snapshots" / revision).is_dir() else "unresolved"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global MODEL_REVISION
    try:
        from FlagEmbedding import BGEM3FlagModel, FlagReranker

        model_state["embedder"] = BGEM3FlagModel(MODEL_NAME, use_fp16=False)
        model_state["reranker"] = FlagReranker(RERANKER_NAME, use_fp16=False)
        MODEL_REVISION = _cached_model_revision(MODEL_NAME)
        model_state["ready"] = True
    except Exception as exc:  # keep the API alive so health reports the loading failure
        model_state["error"] = type(exc).__name__
    yield
    model_state["embedder"] = None
    model_state["reranker"] = None


app = FastAPI(title="Transform Agent RAG Models", lifespan=lifespan)


@app.get("/health")
def health():
    if not model_state["ready"]:
        raise HTTPException(503, {"status": "loading_or_failed", "error": model_state["error"]})
    return {"status": "ok", "embedding_model": MODEL_NAME,
            "embedding_revision": MODEL_REVISION, "reranker_model": RERANKER_NAME}


@app.post("/embed")
def embed(body: EmbedRequest):
    if not model_state["ready"]:
        raise HTTPException(503, "RAG 模型尚未就绪")
    if any(not text.strip() or len(text) > MAX_TEXT_CHARS for text in body.texts):
        raise HTTPException(422, f"每段文本必须非空且不超过 {MAX_TEXT_CHARS} 个字符")
    with model_lock:
        try:
            encoded = model_state["embedder"].encode(
                body.texts,
                batch_size=4,
                max_length=8192,
                return_dense=True,
                return_sparse=True,
                return_colbert_vecs=False,
            )
        except Exception as exc:
            raise HTTPException(503, f"BGE-M3 向量化失败：{type(exc).__name__}") from exc
    dense = encoded["dense_vecs"]
    sparse = encoded["lexical_weights"]
    return {
        "model": MODEL_NAME,
        "revision": MODEL_REVISION,
        "dense": [vector.tolist() if hasattr(vector, "tolist") else list(vector) for vector in dense],
        "sparse": [{str(int(token)): float(weight) for token, weight in weights.items()}
                   for weights in sparse],
    }


@app.post("/rerank")
def rerank(body: RerankRequest):
    if not model_state["ready"]:
        raise HTTPException(503, "RAG 模型尚未就绪")
    if len(body.query) > MAX_TEXT_CHARS or any(not text.strip() or len(text) > MAX_TEXT_CHARS
                                               for text in body.documents):
        raise HTTPException(422, f"查询和文档必须非空且不超过 {MAX_TEXT_CHARS} 个字符")
    pairs = [[body.query, text] for text in body.documents]
    with model_lock:
        try:
            scores = model_state["reranker"].compute_score(pairs, normalize=True,
                                                           batch_size=RERANK_BATCH_SIZE)
        except Exception as exc:
            raise HTTPException(503, f"reranker 排序失败：{type(exc).__name__}") from exc
    if not isinstance(scores, list):
        scores = [scores]
    if len(scores) != len(body.documents):
        raise HTTPException(502, "reranker 返回结果数量不匹配")
    return {"model": RERANKER_NAME,
            "scores": [{"index": index, "score": float(score)} for index, score in enumerate(scores)]}
