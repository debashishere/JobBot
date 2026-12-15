# Store embeddings as SQLite BLOBs with in-process cosine similarity

The initial spec considered `pgvector` and `ChromaDB` for semantic matching alongside SQLite. We chose to store normalized embedding vectors as float32 BLOBs directly in SQLite and compute cosine similarity in-process with `numpy`, eliminating a separate vector database, dual-write sync bugs, and heavy native dependencies while remaining sub-second for single-user job volumes.
