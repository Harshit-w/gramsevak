"""Select an existing scheme knowledge base without creating an empty collection."""


def _open_collection(client, name):
    collection = client.get_collection(name=name, embedding_function=None)
    # Inspect raw JSON, never collection.configuration: that property can
    # instantiate stored embedding functions. Queries always supply embeddings.
    # Refuse custom executable model configuration even in an operator's DB.
    model = getattr(collection, "_model", None)
    configuration = getattr(model, "configuration_json", None)
    if not isinstance(configuration, dict):
        raise ValueError("The scheme collection has an unsupported configuration.")
    pending = [configuration, getattr(model, "serialized_schema", None)]
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            for key, item in value.items():
                if key == "trust_remote_code" and item is not False:
                    raise ValueError("Remote model code is not permitted in scheme storage.")
                if key in {"embedding_function", "sparse_embedding_function"} and item:
                    safe = (
                        item == {"type": "unknown"}
                        or item == {"type": "legacy"}
                        or item == {"type": "known", "name": "default", "config": {}}
                    )
                    if not safe:
                        raise ValueError("Scheme embeddings must be supplied by the application.")
                pending.append(item)
        elif isinstance(value, list):
            pending.extend(value)
    return collection


def select_scheme_collection(client, collection_name=""):
    """Prefer an explicit name, then a populated default or unique scheme collection."""
    if collection_name:
        collection = _open_collection(client, collection_name)
        if collection.count() == 0:
            raise ValueError(f"Configured ChromaDB collection '{collection_name}' is empty.")
        return collection

    populated = []
    for item in client.list_collections():
        collection = _open_collection(client, item.name)
        if collection.count() > 0:
            populated.append(collection)

    for collection in populated:
        if collection.name == "gramsevak_schemes":
            return collection

    scheme_collections = [
        collection for collection in populated
        if collection.name.startswith("gramsevak_")
    ]
    candidates = scheme_collections or populated
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise ValueError(
            "No populated ChromaDB collection found. Attach an indexed database "
            "and set CHROMA_DB_PATH to its folder."
        )

    names = ", ".join(sorted(collection.name for collection in candidates))
    raise ValueError(
        f"Multiple populated ChromaDB collections found: {names}. "
        "Set CHROMA_COLLECTION_NAME in .env to the scheme collection."
    )
