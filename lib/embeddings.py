"""Embedding helper — sentence-transformers (default) with OpenAI fallback.

Used by reflection retrieval (lib/reflection.py) so the recently-most-relevant
reflections (not just the recently-most-recent) can be surfaced to a director
or critic at tick time. Reference for the recency × relevance retrieval
pattern: Park et al. "Generative Agents" (arXiv:2304.03442 §3.2).

Backend selection (first available wins):
  1. sentence-transformers `all-MiniLM-L6-v2` (384 dim, free, local, ~80 MB
     model. Loads once into a module-global; subsequent calls are fast.)
  2. OpenAI `text-embedding-3-small` (1536 dim, ~$0.02/1M tokens) — only if
     `OPENAI_API_KEY` is set in the environment. Used as a fallback so
     papers-net hosts that don't want a local torch install can still embed.

Vectors are stored alongside the originating row in agent_reflections as
JSON-encoded float arrays. The dimension is recorded in the first element
of a 2-tuple if backends differ, but in practice we lock to ST when
available so all stored vectors share the same dim and cosine compare works.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from typing import Sequence


# In-process cache. Reset per-process. For agent reflections we ALSO persist
# the embedding into the row, so this cache only helps with REPEATED queries
# during the same tick.
_CACHE: dict[str, list[float]] = {}

# Backend probing — st_model is loaded lazily (heavy import).
_ST_MODEL = None
_ST_TRIED = False
_ST_NAME = "all-MiniLM-L6-v2"
_ST_DIM = 384

_OPENAI_MODEL = "text-embedding-3-small"
_OPENAI_DIM = 1536

# We pick ONE backend at first successful call and stick to it so all
# vectors in the DB share a dimension. Heterogeneous dims would break
# cosine comparisons.
_BACKEND = None     # 'st' | 'openai' | None (= unavailable)
EMBED_DIM = 0       # set when _BACKEND is set


def _try_load_st():
    global _ST_MODEL, _ST_TRIED, _BACKEND, EMBED_DIM
    if _ST_TRIED:
        return _ST_MODEL is not None
    _ST_TRIED = True
    try:
        # Suppress the torch CUDA warning when no GPU; CPU path is fine.
        import warnings
        warnings.filterwarnings("ignore", message=".*CUDA initialization.*")
        from sentence_transformers import SentenceTransformer
        _ST_MODEL = SentenceTransformer(_ST_NAME, device="cpu")
        if _BACKEND is None:
            _BACKEND = "st"
            EMBED_DIM = _ST_DIM
        return True
    except Exception:
        _ST_MODEL = None
        return False


def _try_openai(text_or_list):
    """Returns (vec, dim) or (None, 0) on failure."""
    global _BACKEND, EMBED_DIM
    if not os.environ.get("OPENAI_API_KEY"):
        return None, 0
    try:
        import litellm
        is_list = isinstance(text_or_list, (list, tuple))
        inputs = list(text_or_list) if is_list else [text_or_list]
        resp = litellm.embedding(
            model=f"openai/{_OPENAI_MODEL}",
            input=[t[:8000] for t in inputs],
            api_key=os.environ.get("OPENAI_API_KEY"),
        )
        vecs = [d["embedding"] for d in resp["data"]]
        if vecs and isinstance(vecs[0], list) and len(vecs[0]) == _OPENAI_DIM:
            if _BACKEND is None:
                _BACKEND = "openai"
                EMBED_DIM = _OPENAI_DIM
            return (vecs if is_list else vecs[0]), _OPENAI_DIM
    except Exception:
        pass
    return None, 0


def _cache_key(text: str) -> str:
    h = hashlib.sha1(f"{_BACKEND or '?'}::{text}".encode("utf-8")).hexdigest()
    return h[:24]


def embed(text: str) -> list[float] | None:
    """Returns the embedding vector for `text`, or None on failure.

    Soft-fail — never raises. Backends in order of preference: sentence-
    transformers (local, free), OpenAI (API). The first successful call
    locks the backend for the process so all stored vectors are uniform-dim.
    """
    text = (text or "").strip()
    if not text:
        return None
    key = _cache_key(text)
    if key in _CACHE:
        return _CACHE[key]

    # 1) Try sentence-transformers (preferred — local, free).
    if _try_load_st():
        try:
            vec = _ST_MODEL.encode(text[:8000], normalize_embeddings=False).tolist()
            _CACHE[key] = vec
            return vec
        except Exception:
            pass

    # 2) Fallback: OpenAI embeddings.
    vec, _ = _try_openai(text[:8000])
    if vec is not None:
        _CACHE[key] = vec
        return vec
    return None


def embed_many(texts: Sequence[str]) -> list[list[float] | None]:
    """Batch embed; returns list of vectors with None for failures."""
    texts = [t or "" for t in texts]
    if not texts:
        return []

    out: list[list[float] | None] = [None] * len(texts)
    miss_idx = []
    miss_texts = []
    for i, t in enumerate(texts):
        if not t.strip():
            continue
        key = _cache_key(t)
        if key in _CACHE:
            out[i] = _CACHE[key]
        else:
            miss_idx.append(i)
            miss_texts.append(t[:8000])
    if not miss_texts:
        return out

    # Try ST batch
    if _try_load_st():
        try:
            vecs = _ST_MODEL.encode(miss_texts, normalize_embeddings=False).tolist()
            for j, v in enumerate(vecs):
                out[miss_idx[j]] = v
                _CACHE[_cache_key(miss_texts[j])] = v
            return out
        except Exception:
            pass

    # Fallback: OpenAI batch
    vecs, _ = _try_openai(miss_texts)
    if isinstance(vecs, list):
        for j, v in enumerate(vecs):
            out[miss_idx[j]] = v
            _CACHE[_cache_key(miss_texts[j])] = v
    return out


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def encode(vec: list[float] | None) -> str | None:
    if vec is None:
        return None
    return json.dumps(vec, separators=(",", ":"))


def decode(blob: str | None) -> list[float] | None:
    if not blob:
        return None
    try:
        v = json.loads(blob)
        # Accept any list of floats; cosine() handles dim mismatch by returning 0.0.
        if isinstance(v, list) and v:
            return v
    except Exception:
        pass
    return None


def backend() -> str:
    """Return the active backend name ('st', 'openai', or 'unavailable')."""
    if _BACKEND:
        return _BACKEND
    if _try_load_st():
        return "st"
    if os.environ.get("OPENAI_API_KEY"):
        return "openai"
    return "unavailable"
