"""nlp-service process role: ``uvicorn app.nlp.server:app`` (HLD §4).

Sentence embeddings with BAAI/bge-small-en-v1.5 (384 dimensions, matching news_item.embedding) through
fastembed's ONNX runtime, on the CPU. Vectors are L2-normalized, so cosine similarity is a dot product.

Financial sentiment with FinBERT (ProsusAI/finbert, ONNX export Xenova/finbert, int8-quantized) on the same
runtime: P(positive), P(negative), P(neutral) per text (HLD §5.3 "FinBERT first pass").
Only reachable inside the Compose network; no auth.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from app.core.logging import setup_logging

MODEL = os.environ.get("TP_EMBED_MODEL", "BAAI/bge-small-en-v1.5")
FINBERT_REPO = os.environ.get("TP_FINBERT_REPO", "Xenova/finbert")
FINBERT_FILE = os.environ.get("TP_FINBERT_FILE", "onnx/model_quantized.onnx")
CACHE = os.environ.get("TP_MODEL_CACHE", "/models")
MAX_TEXTS = 256
MAX_TOKENS = 256  # headlines and summaries; FinBERT allows 512

log = logging.getLogger("app.nlp")
_state: dict = {}
_lock = threading.Lock()  # one inference at a time; the ONNX session uses all cores itself


@asynccontextmanager
async def lifespan(_: FastAPI):
    setup_logging(os.environ.get("TP_LOG_LEVEL", "INFO"))
    from fastembed import TextEmbedding  # heavy import: only in this process

    t = time.monotonic()
    _state["model"] = TextEmbedding(MODEL, cache_dir=CACHE)
    log.info("embedding model loaded", extra={"model": MODEL, "s": round(time.monotonic() - t, 1)})
    t = time.monotonic()
    try:
        _state["finbert"] = FinBert.load(FINBERT_REPO, FINBERT_FILE, CACHE)
        log.info("FinBERT loaded", extra={"model": FINBERT_REPO, "s": round(time.monotonic() - t, 1)})
    except Exception:  # embeddings still serve; the Researcher falls back to LLM-only direction
        log.exception("FinBERT failed to load", extra={"alert": True})
    yield


class FinBert:
    """BERT sequence classifier on onnxruntime; labels come from the model's own config.json."""

    def __init__(self, session, tokenizer, labels: list[str]):
        self._session = session
        self._tok = tokenizer
        self._labels = labels
        self._inputs = {i.name for i in session.get_inputs()}

    @classmethod
    def load(cls, repo: str, onnx_file: str, cache: str) -> FinBert:
        import json

        import onnxruntime as ort
        from huggingface_hub import hf_hub_download
        from tokenizers import Tokenizer

        def get(name: str) -> str:
            return hf_hub_download(repo, name, cache_dir=cache)

        cfg = json.loads(Path(get("config.json")).read_text(encoding="utf-8"))
        labels = [cfg["id2label"][str(i)] for i in range(len(cfg["id2label"]))]
        tok = Tokenizer.from_file(get("tokenizer.json"))
        tok.enable_truncation(MAX_TOKENS)
        tok.enable_padding()
        sess = ort.InferenceSession(get(onnx_file), providers=["CPUExecutionProvider"])
        return cls(sess, tok, labels)

    def predict(self, texts: list[str]) -> list[dict[str, float]]:
        import numpy as np

        enc = self._tok.encode_batch(texts)
        feed = {
            "input_ids": np.array([e.ids for e in enc], dtype=np.int64),
            "attention_mask": np.array([e.attention_mask for e in enc], dtype=np.int64),
            "token_type_ids": np.array([e.type_ids for e in enc], dtype=np.int64),
        }
        logits = self._session.run(None, {k: v for k, v in feed.items() if k in self._inputs})[0]
        z = np.exp(logits - logits.max(axis=1, keepdims=True))
        p = z / z.sum(axis=1, keepdims=True)
        return [{lab: round(float(row[i]), 4) for i, lab in enumerate(self._labels)} for row in p]


app = FastAPI(title="TradePilot nlp-service", lifespan=lifespan)


class EmbedRequest(BaseModel):
    texts: list[str] = Field(max_length=MAX_TEXTS)


class EmbedResponse(BaseModel):
    model: str
    dim: int
    vectors: list[list[float]]


class SentimentResponse(BaseModel):
    model: str
    probs: list[dict[str, float]]  # per text: positive / negative / neutral


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": "model" in _state, "model": MODEL, "finbert": "finbert" in _state}


@app.post("/embed")
def embed(req: EmbedRequest) -> EmbedResponse:  # sync: runs in the threadpool, never blocks the loop
    if not req.texts:
        return EmbedResponse(model=MODEL, dim=0, vectors=[])
    with _lock:
        vecs = [v.tolist() for v in _state["model"].embed(req.texts, batch_size=64)]
    return EmbedResponse(model=MODEL, dim=len(vecs[0]), vectors=vecs)


@app.post("/sentiment")
def sentiment(req: EmbedRequest) -> SentimentResponse:
    fb: FinBert | None = _state.get("finbert")
    if fb is None:
        raise HTTPException(503, "FinBERT not loaded")
    if not req.texts:
        return SentimentResponse(model=FINBERT_REPO, probs=[])
    with _lock:
        probs = [p for i in range(0, len(req.texts), 32) for p in fb.predict(req.texts[i : i + 32])]
    return SentimentResponse(model=FINBERT_REPO, probs=probs)
