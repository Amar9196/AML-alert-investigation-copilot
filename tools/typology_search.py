"""BM25 search over the typology documents, pure Python."""
from __future__ import annotations

import math
import re
from collections import Counter
from pathlib import Path

K1 = 1.5
B = 0.75
_TOKEN = re.compile(r"[a-z0-9_]+")
_cache: dict[str, "Index"] = {}


def tokenize(text: str) -> list[str]:
    return _TOKEN.findall(text.lower())


class Index:
    def __init__(self, directory: Path):
        self.docs: list[dict] = []
        for path in sorted(directory.glob("TYP-*.md")):
            text = path.read_text(encoding="utf-8")
            lines = text.splitlines()
            title = next((ln[2:].strip() for ln in lines if ln.startswith("# ")), path.stem)
            self.docs.append({"typology_id": path.stem, "title": title, "text": text,
                              "tokens": tokenize(text), "excerpt": _excerpt(text)})
        self.tf = [Counter(d["tokens"]) for d in self.docs]
        self.avgdl = (sum(len(d["tokens"]) for d in self.docs) / len(self.docs)) if self.docs else 0.0
        df: Counter = Counter()
        for c in self.tf:
            df.update(c.keys())
        n = len(self.docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def search(self, query: str, top_k: int = 3) -> list[dict]:
        terms = tokenize(query)
        scored = []
        for doc, tf in zip(self.docs, self.tf):
            dl = len(doc["tokens"])
            score = 0.0
            for t in terms:
                f = tf.get(t, 0)
                if not f:
                    continue
                score += self.idf[t] * f * (K1 + 1) / (f + K1 * (1 - B + B * dl / self.avgdl))
            scored.append((score, doc))
        scored.sort(key=lambda x: (-x[0], x[1]["typology_id"]))
        return [{"typology_id": d["typology_id"], "title": d["title"], "score": round(s, 4),
                 "excerpt": d["excerpt"]} for s, d in scored[:top_k]]


def _excerpt(text: str, limit: int = 240) -> str:
    m = re.search(r"## Indicators\s*(.+?)(?:\n## |\Z)", text, re.S)
    body = (m.group(1) if m else text).strip()
    body = " ".join(line.lstrip("- ").strip() for line in body.splitlines() if line.strip())
    return body if len(body) <= limit else body[: limit - 3].rstrip() + "..."


def get_index(directory: Path) -> Index:
    key = str(directory)
    if key not in _cache:
        _cache[key] = Index(directory)
    return _cache[key]


def search(directory: Path, query: str, top_k: int = 3) -> list[dict]:
    return get_index(directory).search(query, top_k)
