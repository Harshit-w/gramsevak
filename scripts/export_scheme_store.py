"""Offline conversion of a TRUSTED local Chroma DB; never run in the web server.

Usage: python -m scripts.export_scheme_store --output data/schemes.sqlite3
Existing outputs are refused. The original knowledge database is not replaced.
"""

import argparse
from contextlib import closing, contextmanager
import json
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory

import numpy as np

from app.config import CHROMA_DB_PATH, CHROMA_COLLECTION_NAME
from app.core.scheme_store import select_scheme_collection
from app.core.readonly_scheme_store import ReadOnlySchemeStore


@contextmanager
def _source_copy(source):
    import chromadb
    with TemporaryDirectory(prefix="gramsevak-export-") as directory:
        copied = Path(directory) / "chroma"
        shutil.copytree(source, copied)
        client = chromadb.PersistentClient(path=str(copied))
        try:
            yield client
        finally:
            # Close native SQLite/index handles before Windows removes the copy.
            client._system.stop()
            from chromadb.api.shared_system_client import SharedSystemClient
            SharedSystemClient.clear_system_cache()


def export_store(source, output, collection_name="", metric=None):
    source = Path(source).resolve(strict=True)
    output = Path(output).resolve()
    if output.exists():
        raise ValueError("Output already exists. Export to a new filename and review before replacing it.")
    if output == source or source in output.parents:
        raise ValueError("Export must be outside the original Chroma directory.")
    output.parent.mkdir(parents=True, exist_ok=True)
    # Chroma can migrate/index its directory on opening: work on a private copy.
    # Stop ingestion while exporting so vector index files and SQLite agree.
    with _source_copy(source) as client:
        collection = select_scheme_collection(client, collection_name)
        if metric is None:
            configuration = collection._model.configuration_json
            schema = getattr(collection._model, "serialized_schema", None) or {}
            defaults = schema.get("defaults", {}).get("float_list", {}).get("vector_index", {}).get("config", {})
            key = schema.get("keys", {}).get("#embedding", {}).get("float_list", {}).get("vector_index", {}).get("config", {})
            metric = key.get("space") or defaults.get("space") or configuration.get("hnsw", {}).get("space") or (collection.metadata or {}).get("hnsw:space", "l2")
        if metric not in {"l2", "cosine", "ip"}:
            raise ValueError("Unsupported source similarity metric.")
        # Exclusive reservation avoids overwriting any existing operator artifact.
        with output.open("xb"):
            pass
        try:
            with closing(sqlite3.connect(output)) as db, db:
                db.executescript("""
                    CREATE TABLE store_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                    CREATE TABLE chunks (id TEXT PRIMARY KEY, document TEXT NOT NULL,
                        metadata_json TEXT NOT NULL, embedding BLOB NOT NULL);
                """)
                dimension = None
                total = collection.count()
                for offset in range(0, total, 500):
                    batch = collection.get(limit=500, offset=offset, include=["documents", "metadatas", "embeddings"])
                    records = []
                    for index, identifier in enumerate(batch["ids"]):
                        vector = np.asarray(batch["embeddings"][index], dtype="<f4")
                        dimension = dimension or vector.size
                        if vector.shape != (dimension,) or not np.isfinite(vector).all():
                            raise ValueError("Source contains an invalid embedding.")
                        records.append((identifier, batch["documents"][index], json.dumps(batch["metadatas"][index], ensure_ascii=False), vector.tobytes()))
                    db.executemany("INSERT INTO chunks VALUES (?, ?, ?, ?)", records)
                db.executemany("INSERT INTO store_metadata VALUES (?, ?)", {
                    "format_version": "1", "collection_name": collection.name,
                    "metric": metric, "dimension": str(dimension),
                }.items())
            exported = ReadOnlySchemeStore(output)
            if exported.count() != total:
                raise ValueError("Export verification failed: chunk count differs.")
            # Compare exact top results against the original vector search.
            sample = collection.get(limit=5, include=["embeddings"])["embeddings"]
            for vector in sample:
                old = collection.query(query_embeddings=[vector.tolist()], n_results=min(5, total), include=["distances"])
                new = exported.query(query_embeddings=[vector.tolist()], n_results=min(5, total), include=["distances"])
                # Equal-distance ties may have a different order in exact search.
                if not np.allclose(sorted(old["distances"][0]), sorted(new["distances"][0]), atol=1e-4):
                    raise ValueError("Export verification failed: similarity results differ.")
            return {"chunks": total, "dimension": dimension, "metric": metric}
        except BaseException:
            output.unlink(missing_ok=True)
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", default=CHROMA_DB_PATH)
    parser.add_argument("--collection", default=CHROMA_COLLECTION_NAME)
    parser.add_argument("--output", required=True)
    parser.add_argument("--metric", choices=["l2", "cosine", "ip"])
    args = parser.parse_args()
    print(json.dumps(export_store(args.source, args.output, args.collection, args.metric)))


if __name__ == "__main__":
    main()
