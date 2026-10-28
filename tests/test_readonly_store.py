import json
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from app.core.readonly_scheme_store import ReadOnlySchemeStore


class ReadOnlyKnowledgeTests(unittest.TestCase):
    def setUp(self):
        self.storage = TemporaryDirectory()
        self.addCleanup(self.storage.cleanup)
        self.path = Path(self.storage.name) / "knowledge.sqlite3"

    def create(self, metric="cosine", invalid_vector=False):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                CREATE TABLE store_metadata (key TEXT PRIMARY KEY, value TEXT);
                CREATE TABLE chunks (id TEXT PRIMARY KEY, document TEXT, metadata_json TEXT, embedding BLOB);
            """)
            db.executemany("INSERT INTO store_metadata VALUES (?, ?)", {
                "format_version": "1", "collection_name": "schemes", "dimension": "2", "metric": metric,
            }.items())
            for identifier, vector in (("a", [1, 0]), ("b", [0, 1]), ("c", [-1, 0])):
                if invalid_vector:
                    vector[0] = float("nan")
                db.execute("INSERT INTO chunks VALUES (?, ?, ?, ?)", (
                    identifier, f"document {identifier}", json.dumps({"scheme": identifier}), np.asarray(vector, dtype="<f4").tobytes(),
                ))
        return ReadOnlySchemeStore(self.path)

    def test_exact_cosine_results_preserve_documents_and_vectors(self):
        store = self.create()
        result = store.query(query_embeddings=[[1, 0]], n_results=3, include=["documents", "embeddings", "distances"])
        self.assertEqual(result["ids"], [["a", "b", "c"]])
        self.assertEqual(result["documents"][0][0], "document a")
        self.assertEqual(result["distances"], [[0, 1, 2]])
        self.assertEqual(store.count(), 3)
        self.assertEqual(len(store.get()["documents"]), 3)
        self.assertFalse(store.vectors.flags.writeable)

    def test_l2_distance_matches_chroma_squared_distance(self):
        store = self.create(metric="l2")
        result = store.query(query_embeddings=[[1, 0]], n_results=3)
        self.assertEqual(result["distances"], [[0, 2, 4]])

    def test_inner_product_distance(self):
        store = self.create(metric="ip")
        self.assertEqual(store.query(query_embeddings=[[1, 0]], n_results=3)["distances"], [[0, 1, 2]])

    def test_invalid_embeddings_refused(self):
        with self.assertRaises(ValueError):
            self.create(invalid_vector=True)

    def test_missing_database_is_not_created(self):
        with self.assertRaises(FileNotFoundError):
            ReadOnlySchemeStore(self.path)
        self.assertFalse(self.path.exists())

    def test_wrong_dimension_and_nan_queries_refused(self):
        store = self.create()
        for vector in ([1, 0, 0], [float("nan"), 0]):
            with self.assertRaises(ValueError):
                store.query(query_embeddings=[vector])


if __name__ == "__main__":
    unittest.main()
