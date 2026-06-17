import gzip
import json
import math
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple


_WORD_RE = re.compile(r"[a-z0-9_]{2,}", re.IGNORECASE)


def _tokenize(text: str) -> List[str]:
    return [t.lower() for t in _WORD_RE.findall(text)]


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
    ):
        self.knowledge_dir = knowledge_dir
        self.index_path = index_path
        self.top_k_default = top_k_default
        self._index: Optional[Dict] = None

    def _iter_docs(self) -> Iterable[Tuple[Path, str]]:
        if not self.knowledge_dir.exists():
            return

        yaml_paths = sorted(list(self.knowledge_dir.rglob("*.yaml")) + list(self.knowledge_dir.rglob("*.yml")))
        if yaml_paths:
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
            return

        for p in sorted(self.knowledge_dir.rglob("*.md")):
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

    def _build_tfidf(self, chunks: List[RagChunk]) -> Dict:
        df: Dict[str, int] = {}
        chunk_tf: List[Dict[str, int]] = []

        for ch in chunks:
            tf: Dict[str, int] = {}
            seen = set()
            for tok in _tokenize(ch.text):
                tf[tok] = tf.get(tok, 0) + 1
                seen.add(tok)
            for tok in seen:
                df[tok] = df.get(tok, 0) + 1
            chunk_tf.append(tf)

        n = max(len(chunks), 1)
        idf: Dict[str, float] = {tok: math.log((n + 1) / (c + 1)) + 1.0 for tok, c in df.items()}

        vectors: List[Dict[str, float]] = []
        norms: List[float] = []
        for tf in chunk_tf:
            vec: Dict[str, float] = {}
            s = 0.0
            for tok, c in tf.items():
                w = (1.0 + math.log(c)) * idf.get(tok, 0.0)
                vec[tok] = w
                s += w * w
            norm = math.sqrt(s) if s > 0 else 1.0
            vectors.append(vec)
            norms.append(norm)

        return {
            "version": 1,
            "knowledge_dir": str(self.knowledge_dir),
            "built_at": int(os.path.getmtime(self.knowledge_dir)) if self.knowledge_dir.exists() else 0,
            "doc_mtime_max": self._knowledge_mtime_max(),
            "chunks": [
                {
                    "chunk_id": ch.chunk_id,
                    "source_path": ch.source_path,
                    "title": ch.title,
                    "text": ch.text,
                }
                for ch in chunks
            ],
            "idf": idf,
            "vectors": vectors,
            "norms": norms,
        }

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

        idx = self._build_tfidf(chunks)
        self.index_path.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(self.index_path, "wt", encoding="utf-8") as f:
            json.dump(idx, f)
        self._index = idx

    def _load_index(self) -> Optional[Dict]:
        try:
            with gzip.open(self.index_path, "rt", encoding="utf-8") as f:
                return json.load(f)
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

    def retrieve(self, query: str, top_k: Optional[int] = None) -> List[Dict[str, str]]:
        if not query:
            return []
        self.ensure_fresh()
        if not self._index:
            return []

        top_k = top_k or self.top_k_default
        idf: Dict[str, float] = self._index.get("idf", {})
        vectors: List[Dict[str, float]] = self._index.get("vectors", [])
        norms: List[float] = self._index.get("norms", [])
        chunks: List[Dict[str, str]] = self._index.get("chunks", [])

        q_tf: Dict[str, int] = {}
        for tok in _tokenize(query):
            q_tf[tok] = q_tf.get(tok, 0) + 1
        q_vec: Dict[str, float] = {}
        s = 0.0
        for tok, c in q_tf.items():
            w = (1.0 + math.log(c)) * idf.get(tok, 0.0)
            if w <= 0:
                continue
            q_vec[tok] = w
            s += w * w
        q_norm = math.sqrt(s) if s > 0 else 1.0

        scored: List[Tuple[float, int]] = []
        for i, vec in enumerate(vectors):
            dot = 0.0
            for tok, w in q_vec.items():
                vw = vec.get(tok)
                if vw is not None:
                    dot += w * vw
            denom = (q_norm * (norms[i] if i < len(norms) else 1.0))
            sim = dot / denom if denom > 0 else 0.0
            if sim > 0:
                scored.append((sim, i))

        scored.sort(reverse=True)
        out: List[Dict[str, str]] = []
        for sim, i in scored[:top_k]:
            ch = chunks[i]
            out.append(
                {
                    "source": ch.get("source_path", ""),
                    "title": ch.get("title", ""),
                    "text": ch.get("text", ""),
                }
            )
        return out
