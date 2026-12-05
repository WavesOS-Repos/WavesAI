"""
WavesAI Local RAG — hybrid BM25 + semantic retrieval over knowledge/
======================================================================

What changed from the original version and why
------------------------------------------------
The original implementation scored chunks with manually-computed TF-IDF
cosine similarity. That's pure keyword overlap: a query has to share actual
words with a chunk to find it at all. It works fine for "what is pacman" if
a chunk literally contains the word "pacman," but fails on paraphrases —
"who built you" won't find a chunk written as "WavesAI was created by..."
because there's near-zero word overlap. This was a real, confirmed
contributor to "doesn't understand the user prompts properly."

This version keeps the same document loading/chunking (still supports
knowledge/ as .yaml or .md) and the same external interface — retrieve()
still returns the same list of {source, title, text} dicts, so wavesai.py
needs no changes to call this — but replaces the scoring with:

  1. BM25 (Okapi BM25, k1=1.5, b=0.75) instead of ad-hoc TF-IDF cosine sim.
     BM25 handles term-frequency saturation correctly (a word appearing 10x
     isn't 10x more relevant) and is the standard, well-tested lexical
     ranking algorithm — this is what Elasticsearch/Lucene use by default.

  2. Optional semantic embeddings (sentence-transformers all-MiniLM-L6-v2,
     CPU-only, ~80MB) that catch paraphrases BM25 can't. This is optional:
     if sentence-transformers isn't installed, everything still works with
     BM25 alone — same defensive-import pattern the rest of the codebase
     already uses for torch/whisper/sounddevice/etc.
     Install with: pip install sentence-transformers --break-system-packages

  3. Reciprocal Rank Fusion (RRF) to combine the two rankings. RRF just
     needs each method's RANK (1st, 2nd, 3rd...), not its raw score, which
     sidesteps the headache of BM25 and cosine-similarity living on
     completely different scales.

  4. A small identity/capability-query boost: if the question is plausibly
     about who the assistant is or what it can do, chunks whose title/path
     contains "identity," "capabilit," "about," or "self" get a rank boost.
     This is a pragmatic heuristic, not a replacement for actually having
     good identity/capability content in knowledge/ — see identity.md /
     capabilities.md.
"""

import gzip
import json
import math
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple


_WORD_RE = re.compile(r"[a-z0-9_]{2,}", re.IGNORECASE)

# Standard English stopwords. Without filtering these, common words like
# "the"/"is"/"what" can produce small but nonzero BM25 scores purely from
# incidental overlap — confirmed via testing: a weather query was matching
# an unrelated identity chunk purely because both happened to contain "the."
_STOPWORDS = frozenset("""
a an the this that these those is are was were be been being am
i you he she it we they me him her us them my your his its our their
do does did doing have has had having
of in on at by for with about against between into through during
before after above below to from up down out off over under again
further then once here there when where why how all any both each
few more most other some such no nor not only own same so than too very
can will just should now and or but if because as until while
what which who whom
""".split())

# Plain keyword check for "is this query about the assistant itself" — cheap,
# no model call needed, just a rank-boost nudge for retrieval.
_IDENTITY_QUERY_RE = re.compile(
    r"\b(who are you|what are you|your name|about yourself|who (built|made|created) you|"
    r"what can you do|your abilities|your capabilities|what do you do|introduce yourself)\b",
    re.IGNORECASE,
)
_IDENTITY_FILE_HINTS = ("identity", "capabilit", "about", "self")

# Lazy import: only pay the torch/sentence-transformers cost if it's actually
# installed AND retrieval is actually used.
_SBERT_MODEL = None
_SBERT_LOAD_ATTEMPTED = False
_SBERT_MODEL_NAME = "all-MiniLM-L6-v2"


def _get_sbert_model():
    """Lazily load the sentence-transformers model on CPU. Returns None if
    not installed — callers must handle that by skipping the semantic layer,
    not by crashing. CPU-only on purpose: the GPU is already shared between
    the LLM and Whisper; this model is tiny enough that CPU inference on a
    handful of short chunks/queries is a few milliseconds, not worth fighting
    over VRAM for."""
    global _SBERT_MODEL, _SBERT_LOAD_ATTEMPTED
    if _SBERT_MODEL is not None or _SBERT_LOAD_ATTEMPTED:
        return _SBERT_MODEL
    _SBERT_LOAD_ATTEMPTED = True
    try:
        from sentence_transformers import SentenceTransformer
        _SBERT_MODEL = SentenceTransformer(_SBERT_MODEL_NAME, device="cpu")
    except Exception:
        _SBERT_MODEL = None
    return _SBERT_MODEL


def _tokenize(text: str) -> List[str]:
    return [t for t in (w.lower() for w in _WORD_RE.findall(text)) if t not in _STOPWORDS]


def _cosine(a: List[float], b: List[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)


@dataclass
class RagChunk:
    chunk_id: str
    source_path: str
    title: str
    text: str


class LocalRAG:
    def __init__(
        self,
        knowledge_dir: Path,
        index_path: Path,
        top_k_default: int = 6,
        use_semantic: bool = True,
    ):
        self.knowledge_dir = knowledge_dir
        self.index_path = index_path
        self.top_k_default = top_k_default
        self.use_semantic = use_semantic
        self._index: Optional[Dict] = None

    # ── Document loading (unchanged from the original — still good) ───────

    def _iter_docs(self) -> Iterable[Tuple[Path, str]]:
        if not self.knowledge_dir.exists():
            return

        yaml_paths = sorted(list(self.knowledge_dir.rglob("*.yaml")) + list(self.knowledge_dir.rglob("*.yml")))
        md_paths = sorted(self.knowledge_dir.rglob("*.md"))

        # Read BOTH yaml and markdown — the original only read yaml if any
        # yaml existed at all, silently ignoring every .md file in that case.
        # That's a real gap: a knowledge/ folder mixing identity.md with a
        # few structured .yaml docs would have had the .md files silently
        # excluded from retrieval entirely.
        for p in yaml_paths:
            try:
                raw = p.read_text(encoding="utf-8", errors="replace")
                doc = self._parse_simple_yaml(raw)
                title = doc.get("title") or p.stem
                body = doc.get("body") or ""
                text = f"# {title}\n\n{body}".strip() + "\n"
                yield p, text
            except Exception:
                continue

        for p in md_paths:
            try:
                yield p, p.read_text(encoding="utf-8", errors="replace")
            except Exception:
                continue

    def _parse_simple_yaml(self, raw: str) -> Dict[str, str]:
        """Parse a minimal subset of YAML used by our knowledge docs.

        Supported structure:

        title: "..."
        body: |-
          multi-line
          text
        """
        out: Dict[str, str] = {}
        lines = raw.splitlines()
        i = 0
        while i < len(lines):
            line = lines[i]
            if not line.strip() or line.lstrip().startswith("#"):
                i += 1
                continue

            if line.startswith("title:"):
                v = line.split(":", 1)[1].strip()
                if (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
                    v = v[1:-1]
                out["title"] = v
                i += 1
                continue

            if line.startswith("body:"):
                rest = line.split(":", 1)[1].strip()
                if rest.startswith("|"):
                    i += 1
                    body_lines: List[str] = []
                    while i < len(lines):
                        l2 = lines[i]
                        if l2.startswith("  "):
                            body_lines.append(l2[2:])
                            i += 1
                            continue
                        if not l2.strip():
                            body_lines.append("")
                            i += 1
                            continue
                        break
                    out["body"] = "\n".join(body_lines).rstrip() + "\n"
                    continue

                out["body"] = rest
                i += 1
                continue

            i += 1
        return out

    def _chunk_markdown(self, path: Path, text: str, max_tokens: int = 350) -> List[RagChunk]:
        lines = text.splitlines()
        current_title = path.name
        buf: List[str] = []
        chunks: List[RagChunk] = []

        def flush():
            nonlocal buf
            if not buf:
                return
            body = "\n".join(buf).strip()
            buf = []
            if not body:
                return
            tokens = _tokenize(body)
            if not tokens:
                return
            chunk_id = f"{path.as_posix()}::{len(chunks)}"
            chunks.append(
                RagChunk(
                    chunk_id=chunk_id,
                    source_path=str(path.relative_to(self.knowledge_dir).as_posix()),
                    title=current_title,
                    text=body,
                )
            )

        for line in lines:
            if line.startswith("#"):
                flush()
                current_title = line.lstrip("#").strip() or current_title
                continue
            if not line.strip():
                buf.append("")
                continue
            buf.append(line)
            if len(_tokenize("\n".join(buf))) >= max_tokens:
                flush()

        flush()
        return chunks

    # ── BM25 index build ────────────────────────────────────────────────

    def _build_bm25(self, chunks: List[RagChunk]) -> Dict:
        """Precompute everything BM25 needs: per-chunk term frequencies,
        document lengths, document frequency per term, and average doc
        length — so retrieve() only has to do the cheap scoring step."""
        df: Dict[str, int] = {}
        chunk_tf: List[Dict[str, int]] = []
        doc_lens: List[int] = []

        for ch in chunks:
            toks = _tokenize(ch.text)
            doc_lens.append(len(toks))
            tf: Dict[str, int] = {}
            for tok in toks:
                tf[tok] = tf.get(tok, 0) + 1
            for tok in tf:
                df[tok] = df.get(tok, 0) + 1
            chunk_tf.append(tf)

        n = max(len(chunks), 1)
        avgdl = (sum(doc_lens) / n) if n else 1.0

        # Lucene/Robertson-Walker style IDF — stays non-negative even for
        # very common terms (the classic probabilistic BM25 IDF can go
        # negative, which causes very common query terms to actively
        # penalize a document instead of just contributing little).
        idf: Dict[str, float] = {
            tok: math.log(1 + (n - c + 0.5) / (c + 0.5)) for tok, c in df.items()
        }

        return {
            "chunk_tf": chunk_tf,
            "doc_lens": doc_lens,
            "avgdl": avgdl,
            "idf": idf,
        }

    def _bm25_score(self, q_tokens: List[str], bm25_idx: Dict, k1: float = 1.5, b: float = 0.75) -> List[float]:
        chunk_tf = bm25_idx["chunk_tf"]
        doc_lens = bm25_idx["doc_lens"]
        avgdl = bm25_idx["avgdl"] or 1.0
        idf = bm25_idx["idf"]

        q_counts: Dict[str, int] = {}
        for t in q_tokens:
            q_counts[t] = q_counts.get(t, 0) + 1

        scores = [0.0] * len(chunk_tf)
        for i, tf in enumerate(chunk_tf):
            dl = doc_lens[i] or 1
            s = 0.0
            for tok in q_counts:
                f = tf.get(tok)
                if not f:
                    continue
                term_idf = idf.get(tok, 0.0)
                denom = f + k1 * (1 - b + b * dl / avgdl)
                s += term_idf * (f * (k1 + 1)) / denom
            scores[i] = s
        return scores

    # ── Semantic embeddings (optional) ─────────────────────────────────

    def _build_embeddings(self, chunks: List[RagChunk]) -> Optional[List[List[float]]]:
        model = _get_sbert_model()
        if model is None or not chunks:
            return None
        try:
            vecs = model.encode([ch.text for ch in chunks], show_progress_bar=False)
            return [v.tolist() for v in vecs]
        except Exception:
            return None

    def _embed_query(self, query: str) -> Optional[List[float]]:
        model = _get_sbert_model()
        if model is None:
            return None
        try:
            return model.encode([query], show_progress_bar=False)[0].tolist()
        except Exception:
            return None

    # ── Index persistence ──────────────────────────────────────────────

    def _knowledge_mtime_max(self) -> float:
        m = 0.0
        if not self.knowledge_dir.exists():
            return 0.0
        for p in list(self.knowledge_dir.rglob("*.md")) + list(self.knowledge_dir.rglob("*.yaml")) + list(self.knowledge_dir.rglob("*.yml")):
            try:
                m = max(m, p.stat().st_mtime)
            except Exception:
                continue
        return m

    def build_and_persist(self) -> None:
        docs: List[Tuple[Path, str]] = list(self._iter_docs())
        chunks: List[RagChunk] = []
        for p, text in docs:
            chunks.extend(self._chunk_markdown(p, text))

        bm25_idx = self._build_bm25(chunks)
        embeddings = self._build_embeddings(chunks) if self.use_semantic else None

        idx = {
            "version": 2,
            "knowledge_dir": str(self.knowledge_dir),
            "doc_mtime_max": self._knowledge_mtime_max(),
            "chunks": [
                {"chunk_id": ch.chunk_id, "source_path": ch.source_path,
                 "title": ch.title, "text": ch.text}
                for ch in chunks
            ],
            "bm25": bm25_idx,
            "embeddings": embeddings,   # None if semantic layer unavailable
            "embedding_model": _SBERT_MODEL_NAME if embeddings is not None else None,
        }

        self.index_path.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(self.index_path, "wt", encoding="utf-8") as f:
            json.dump(idx, f)
        self._index = idx

    def _load_index(self) -> Optional[Dict]:
        try:
            with gzip.open(self.index_path, "rt", encoding="utf-8") as f:
                idx = json.load(f)
            # Force a rebuild if this is the old TF-IDF-only index format —
            # it doesn't have the "bm25" key this version requires.
            if idx.get("version") != 2 or "bm25" not in idx:
                return None
            return idx
        except Exception:
            return None

    def ensure_loaded(self) -> None:
        if self._index is not None:
            return
        self._index = self._load_index()

    def ensure_fresh(self) -> None:
        self.ensure_loaded()
        if self._index is None:
            self.build_and_persist()
            return
        try:
            stored_mtime = float(self._index.get("doc_mtime_max", 0.0))
        except Exception:
            stored_mtime = 0.0
        if self._knowledge_mtime_max() > stored_mtime:
            self.build_and_persist()

    # ── Retrieval ───────────────────────────────────────────────────────

    def retrieve(self, query: str, top_k: Optional[int] = None) -> List[Dict[str, str]]:
        if not query:
            return []
        self.ensure_fresh()
        if not self._index:
            return []

        top_k = top_k or self.top_k_default
        chunks: List[Dict[str, str]] = self._index.get("chunks", [])
        if not chunks:
            return []

        q_tokens = _tokenize(query)

        # ── BM25 ranking ────────────────────────────────────────────────
        bm25_scores = self._bm25_score(q_tokens, self._index["bm25"])
        bm25_ranked = sorted(range(len(chunks)), key=lambda i: bm25_scores[i], reverse=True)
        bm25_ranked = [i for i in bm25_ranked if bm25_scores[i] > 0]

        # ── Semantic ranking (skipped cleanly if unavailable) ─────────────
        semantic_ranked: List[int] = []
        embeddings = self._index.get("embeddings")
        if embeddings:
            q_vec = self._embed_query(query)
            if q_vec is not None:
                sims = [(_cosine(q_vec, embeddings[i]), i) for i in range(len(embeddings))]
                sims.sort(reverse=True)
                semantic_ranked = [i for sim, i in sims if sim > 0.2]

        # ── Reciprocal Rank Fusion ─────────────────────────────────────
        # RRF needs only each method's RANK, not its raw score — this avoids
        # having to normalise BM25 scores and cosine similarities onto a
        # shared scale, which is the usual headache with hybrid search.
        RRF_K = 60
        rrf_scores: Dict[int, float] = {}
        for rank, i in enumerate(bm25_ranked):
            rrf_scores[i] = rrf_scores.get(i, 0.0) + 1.0 / (RRF_K + rank + 1)
        for rank, i in enumerate(semantic_ranked):
            rrf_scores[i] = rrf_scores.get(i, 0.0) + 1.0 / (RRF_K + rank + 1)

        if not rrf_scores and not _IDENTITY_QUERY_RE.search(query):
            return []

        # ── Identity/capability query guarantee ───────────────────────
        # BM25 needs literal word overlap, and the semantic layer is
        # optional — so "who are you" can legitimately match ZERO chunks if
        # identity.md never literally uses the words "who," "are," or "you,"
        # and sentence-transformers isn't installed. Multiplying existing
        # scores (the original approach) does nothing when there ARE no
        # existing scores. Instead, for identity-style queries, explicitly
        # pull in every chunk whose source/title hints at being about the
        # assistant itself, regardless of whether BM25/semantic found it —
        # this is what actually guarantees "doesn't know who it is" can't
        # happen again as long as identity.md / capabilities.md exist.
        if _IDENTITY_QUERY_RE.search(query):
            for i, ch in enumerate(chunks):
                hint_text = (ch.get("source_path", "") + " " + ch.get("title", "")).lower()
                if any(h in hint_text for h in _IDENTITY_FILE_HINTS):
                    # Scale up existing signal (preserves which chunk BM25/
                    # semantic already thought was more relevant) and add a
                    # small floor so a chunk with zero prior signal still
                    # gets included rather than losing to pure chance. A
                    # flat floor here (an earlier version of this) made
                    # every identity/capability chunk look equally relevant
                    # and let alphabetical file order decide ties — fixed by
                    # multiplying instead of overwriting.
                    rrf_scores[i] = rrf_scores.get(i, 0.0) * 3.0 + 0.001

        if not rrf_scores:
            return []

        ranked_indices = sorted(rrf_scores.keys(), key=lambda i: rrf_scores[i], reverse=True)

        out: List[Dict[str, str]] = []
        for i in ranked_indices[:top_k]:
            ch = chunks[i]
            out.append({
                "source": ch.get("source_path", ""),
                "title": ch.get("title", ""),
                "text": ch.get("text", ""),
            })
        return out
