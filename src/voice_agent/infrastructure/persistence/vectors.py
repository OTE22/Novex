"""Content-addressed local vector cache. The caller supplies the complete allowed document set on every search."""
from contextlib import closing
from hashlib import sha256
from math import hypot, isfinite
import sqlite3
from struct import pack, unpack
from threading import Lock
from time import monotonic

from voice_agent.application.ports.embeddings import EmbeddingProvider


BATCH = 16
MAX_ROWS = 24000
MAX_PARTS = 12000


def normalize(values):
    if not isinstance(values, (list, tuple)) or not 1 <= len(values) <= 4096 or any(
            type(v) not in (int, float) for v in values):
        raise ValueError("Invalid embedding dimensions.")
    length = hypot(*values)
    if not length or not isfinite(length):
        raise ValueError("Invalid embedding values.")
    return tuple(v / length for v in values)


def chunks(entries):
    """Embed short descriptions and up to four passages per page. Full-text search still covers the entire page."""
    for name, text in entries.items():
        if text.startswith("<!-- novex-evidence "):
            text = text.partition("\n")[2]
        text = text[:4800].strip()
        for start in range(0, max(1, len(text)), 1200):
            yield name, name + "\n" + text[start:start + 1200]


class VectorIndex:
    """Score only the active catalog, caching document vectors in private SQLite and one query in memory."""

    def __init__(self, home, provider: EmbeddingProvider, threshold):
        self.path = home / "memory" / "knowledge.sqlite3"
        self.provider, self.threshold = provider, threshold
        self.lock = Lock()
        self.last_query = None
        self.retry_at = 0
        self.problem = None

    def _open(self):
        path = self.path
        if path.resolve() != path or (path.exists() and path.stat().st_nlink != 1):
            raise ValueError("Unsafe cache location.")
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not path.exists():
            path.touch(mode=0o600, exist_ok=True)
        db = sqlite3.connect(path, timeout=0.3)
        try:
            db.execute("CREATE TABLE IF NOT EXISTS vectors (digest BLOB PRIMARY KEY, value BLOB NOT NULL)")
        except Exception:
            db.close()
            raise
        return db

    def _encode(self, texts, query, stats, timeout):
        rows, tokens = self.provider.embed(texts, query=query, timeout=timeout)
        if len(rows) != len(texts):
            raise ValueError("Incomplete embedding response.")
        results = [normalize(row) for row in rows]
        if len({len(v) for v in results}) != 1:
            raise ValueError("Inconsistent embedding dimensions.")
        stats["embedding_tokens"] += tokens
        return results

    def search(self, entries, query, action="search"):
        start = monotonic()
        stats = dict(model=self.provider.model, mode="keyword", cached=0, embedded=0, parts=0,
                     embedding_tokens=0, pending=0)
        if action == "search" and self.retry_at > start:
            return {}, {**stats, "problem": self.problem}
        if not self.lock.acquire(timeout=0.2 if action != "rebuild" else 3):
            return {}, {**stats, "problem": "index busy"}
        try:
            scores = self._search(entries, query, action, stats, start)
            stats["mode"] = "hybrid"
            self.retry_at = 0
            return scores, stats
        except Exception as exc:
            # An optional adapter or a broken cache must never block the keyword path or leak provider content.
            self.problem = ("cache unavailable" if isinstance(exc, (sqlite3.Error, OSError)) and not isinstance(exc, TimeoutError) else
                            "model missing" if type(exc) is LookupError else "embedding service unavailable")
            stats["problem"] = self.problem
            self.retry_at = monotonic() + 10
            self.last_query = None
            return {}, stats
        finally:
            self.lock.release()

    def _search(self, entries, query, action, stats, start):
        namespace = self.provider.fingerprint().encode() + b"\x00"
        rebuild = action == "rebuild"
        deadline = start + (60 if rebuild else 4)
        documents = {}
        for name, text in chunks(entries):
            if len(documents) >= MAX_PARTS:
                raise ValueError("Vector catalog too large.")
            documents[sha256(namespace + text.encode()).digest()] = (name, text)
        stats["parts"] = len(documents)
        scores = {}
        with closing(self._open()) as db:
            # Never enumerate the database to find candidates. Hidden and deleted items cannot be returned.
            vectors = {}
            keys = list(documents)
            if not rebuild:
                for start_at in range(0, len(keys), 400):
                    group = keys[start_at:start_at + 400]
                    sql = "SELECT digest, value FROM vectors WHERE digest IN (" + ",".join("?" * len(group)) + ")"
                    for key, raw in db.execute(sql, group):
                        if 0 < len(raw) <= 16384 and len(raw) % 4 == 0:
                            vectors[key] = raw
            stats["cached"] = len(vectors)
            missing = [key for key in keys if key not in vectors]
            stats["pending"] = len(missing)
            if action == "status":
                return {}
            for offset in range(0, len(missing), BATCH):
                if (not rebuild and offset >= 2 * BATCH) or monotonic() >= deadline:
                    break
                batch = missing[offset:offset + BATCH]
                rows = self._encode([documents[k][1] for k in batch], False, stats,
                                    min(15, max(0.1, deadline - monotonic())))
                encoded = {key: pack(f"<{len(v)}f", *v) for key, v in zip(batch, rows)}
                with db:
                    db.executemany("INSERT OR REPLACE INTO vectors VALUES (?, ?)", encoded.items())
                    db.execute("DELETE FROM vectors WHERE rowid IN (SELECT rowid FROM vectors ORDER BY rowid "
                               "LIMIT max(0, (SELECT count(*) FROM vectors) - ?))", (MAX_ROWS,))
                vectors.update(encoded)
                stats["embedded"] += len(batch)
                stats["pending"] -= len(batch)
            if missing and not vectors and monotonic() >= deadline:
                raise TimeoutError
            if not query.strip() or not vectors:
                return {}
            text = query.strip()[:1600]
            key = sha256(namespace + text.encode()).digest()
            if not self.last_query or self.last_query[0] != key or self.last_query[1] < monotonic():
                if monotonic() >= deadline:
                    raise TimeoutError
                vector, = self._encode([text], True, stats, max(0.1, deadline - monotonic()))
                self.last_query = (key, monotonic() + 30, vector)
            query_vector = self.last_query[2]
            fmt = f"<{len(query_vector)}f"
            for key, raw in vectors.items():
                name = documents[key][0]
                vector = unpack(fmt, raw)
                score = sum(x * y for x, y in zip(query_vector, vector))
                if not isfinite(score) or abs(score) > 1.0001:
                    raise ValueError("Invalid vector cache.")
                if score >= self.threshold:
                    scores[name] = max(score, scores.get(name, -1))
        return scores
