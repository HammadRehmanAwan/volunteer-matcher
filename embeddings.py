"""
Optional similarity fallback for the word list (used only with --embeddings).

When a volunteer's want contains none of the word-list terms, this module asks a
small, free embedding model which concept the want is closest to. It runs on the
local machine: no API key and no paid service.

    pip install fastembed        # one-off; pulls in onnxruntime (no PyTorch)
    python match.py --case A --embeddings --want "3:support one person at a time"

The first run downloads the model (BAAI/bge-small-en-v1.5, about 65 MB) to the
cache folder below; after that it works offline.

Rules, deliberately strict because a wrong mapping is worse than none:
  * only runs for wants the word list could not map
  * picks at most ONE concept per want: the closest vocabulary term must score
    >= MIN_SIMILARITY and beat the best term of any other concept by MIN_MARGIN
  * every mapping is printed as [derived: similarity ...] with the nearest term,
    and listed as a suggested word-list addition for a coordinator to approve
"""
from __future__ import annotations

from pathlib import Path

MODEL_NAME = "BAAI/bge-small-en-v1.5"
MIN_SIMILARITY = 0.75
MIN_MARGIN = 0.07
CACHE_DIR = Path(__file__).resolve().parent / ".model-cache"


class EmbeddingFallback:
    def __init__(self, lexicon: dict, model_name: str = MODEL_NAME,
                 min_similarity: float = MIN_SIMILARITY, min_margin: float = MIN_MARGIN):
        try:
            import numpy as np
            from fastembed import TextEmbedding
        except ImportError as exc:  # keep the core prototype usable without it
            raise SystemExit("The --embeddings option needs fastembed: pip install fastembed") from exc
        self.np = np
        self.model = TextEmbedding(model_name, cache_dir=str(CACHE_DIR))
        self.model_name = model_name
        self.min_similarity, self.min_margin = min_similarity, min_margin
        # embed every vocabulary term once (terms only - labels such as
        # "group or team work" attract any phrase starting with "work")
        self.terms = [(cid, t) for cid, c in lexicon["concepts"].items() for t in c["terms"]]
        self.term_vecs = self._embed([t for _, t in self.terms])

    def _embed(self, texts):
        vecs = self.np.array(list(self.model.embed(texts)))
        return vecs / self.np.linalg.norm(vecs, axis=1, keepdims=True)

    def best_concept(self, text: str) -> dict | None:
        """Return {concept, similarity, nearest_term, runner_up, margin} or None."""
        sims = self._embed([text])[0] @ self.term_vecs.T
        best: dict[str, tuple[float, str]] = {}
        for (cid, term), s in zip(self.terms, sims):
            if s > best.get(cid, (-1.0, ""))[0]:
                best[cid] = (float(s), term)
        ranked = sorted(best.items(), key=lambda kv: -kv[1][0])
        (c1, (s1, t1)), (c2, (s2, _)) = ranked[0], ranked[1]
        if s1 >= self.min_similarity and s1 - s2 >= self.min_margin:
            return {"concept": c1, "similarity": round(s1, 2), "nearest_term": t1,
                    "runner_up": c2, "margin": round(s1 - s2, 2)}
        return None
