"""Data-only scheme retrieval: read-only SQLite plus exact NumPy vector search.

The public server never reconstructs embedding functions or executes serialized
Python objects. Deploy an operator-created export as a read-only artifact.
"""

import json
from contextlib import closing
from pathlib import Path
import sqlite3

import numpy as np


class ReadOnlySchemeStore:
    def __init__(self, path):
        self.path = Path(path).resolve(strict=True)
        if self.path.stat().st_size > 256 * 1024 * 1024:
            raise ValueError("Scheme knowledge export exceeds 256 MiB.")
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            metadata = dict(db.execute("SELECT key, value FROM store_metadata"))
            if metadata.get("format_version") != "1":
                raise ValueError("Unsupported scheme knowledge format.")
            self.name = metadata["collection_name"]
            self.metric = metadata["metric"]
            dimension = int(metadata["dimension"])
            if self.metric not in {"cosine", "l2", "ip"} or not 1 <= dimension <= 4096:
                raise ValueError("Invalid scheme vector configuration.")
            count = db.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
            if not 1 <= count <= 100000 or count * dimension * 4 > 128 * 1024 * 1024:
                raise ValueError("Scheme knowledge export is empty or too large.")
            rows = db.execute("SELECT id, document, metadata_json, embedding FROM chunks ORDER BY id").fetchall()
        self.ids, self.documents, self.metadatas = [], [], []
        vectors = []
        for identifier, document, metadata_json, embedding in rows:
            if not isinstance(identifier, str) or not isinstance(document, str):
                raise ValueError("Invalid scheme document.")
            metadata = json.loads(metadata_json)
            if metadata is not None and not isinstance(metadata, dict):
                raise ValueError("Invalid scheme metadata.")
            vector = np.frombuffer(embedding, dtype="<f4")
            if vector.shape != (dimension,) or not np.isfinite(vector).all():
                raise ValueError("Invalid scheme embedding.")
            self.ids.append(identifier)
            self.documents.append(document)
            self.metadatas.append(metadata)
            vectors.append(vector)
        self.vectors = np.stack(vectors)
        self.vectors.setflags(write=False)
        self._norms = np.linalg.norm(self.vectors, axis=1)

    def count(self):
        return len(self.ids)

    def get(self):
        return {"ids": list(self.ids), "documents": list(self.documents), "metadatas": list(self.metadatas)}

    def query(self, *, query_embeddings, n_results=5, include=None):
        include = set(include or ("documents", "metadatas", "distances"))
        if not include.issubset({"documents", "metadatas", "distances", "embeddings"}):
            raise ValueError("Unsupported scheme query fields.")
        queries = np.asarray(query_embeddings, dtype=np.float32)
        if queries.ndim != 2 or queries.shape[1] != self.vectors.shape[1] or not np.isfinite(queries).all():
            raise ValueError("Invalid scheme query embedding.")
        if type(n_results) is not int or not 1 <= n_results <= 100:
            raise ValueError("Invalid result count.")
        result = {"ids": [], **{field: [] for field in include}}
        for vector in queries:
            if self.metric == "cosine":
                denominator = self._norms * np.linalg.norm(vector)
                similarity = np.divide(self.vectors @ vector, denominator, out=np.zeros(self.count(), dtype=np.float32), where=denominator != 0)
                distances = 1 - similarity
            elif self.metric == "ip":
                distances = 1 - self.vectors @ vector
            else:
                distances = np.sum((self.vectors - vector) ** 2, axis=1)
            order = np.argsort(distances, kind="stable")[:min(n_results, self.count())]
            result["ids"].append([self.ids[index] for index in order])
            fields = {"documents": self.documents, "metadatas": self.metadatas, "embeddings": self.vectors, "distances": distances}
            for field in include:
                result[field].append([fields[field][index] for index in order])
        return result
