"""
Semantic response cache for AyushGPT.

Two lookup tiers, cheapest first:

1. Exact match: the normalized question is hashed (SHA-256 of lowercased,
   punctuation-stripped, whitespace-collapsed text) and looked up via a plain
   indexed MongoDB query. Costs no embedding call and no vector search.
2. Semantic match: only on an exact-miss, the question's embedding is compared
   against stored question embeddings via Atlas vector search. Catches
   paraphrases ("tell me about your internship" vs "how was your internship").

Answers are always stored as plain text; only the question's embedding is
persisted, reusing the vector already computed for the request.

Bounded size with LFU eviction: entries carry hit_count and last_used, and
when the collection exceeds CACHE_MAX_ENTRIES the least frequently used ones
(least recently used as tiebreaker) are evicted after every insert.

Requires a vector search index on the cache collection in Atlas:
    Collection : ayushgpt_db.response_cache
    Index name : cache_index
    Type       : vector
    Path       : embedding
    Dimensions : 384
    Metric     : cosine
"""

import hashlib
import os
import re
from datetime import datetime, timedelta

from pymongo import MongoClient

# --- Cache Configuration ---
# Atlas vectorSearchScore for cosine similarity = (1 + cosine) / 2,
# so a cosine threshold of 0.93 maps to a score of ~0.965.
CACHE_COSINE_THRESHOLD = float(os.getenv("CACHE_SIMILARITY_THRESHOLD", "0.93"))
CACHE_TTL_DAYS = int(os.getenv("CACHE_TTL_DAYS", "7"))
CACHE_MAX_ENTRIES = int(os.getenv("CACHE_MAX_ENTRIES", "500"))
CACHE_INDEX_NAME = "cache_index"


def _normalize_question(question: str) -> str:
    """Lowercase, strip punctuation, and collapse whitespace."""
    text = question.lower().strip()
    text = re.sub(r"[^\w\s]", " ", text)
    return re.sub(r"\s+", " ", text)


def _question_hash(question: str) -> str:
    return hashlib.sha256(_normalize_question(question).encode("utf-8")).hexdigest()


class SemanticCache:
    def __init__(self, mongo_client: MongoClient, db_name: str, collection_name: str):
        self.collection = mongo_client[db_name][collection_name]
        try:
            self.collection.create_index([("question_hash", 1)])
        except Exception:
            pass

    # --- Internal helpers ---

    def _serve(self, hit: dict) -> str | None:
        """Validate an entry's TTL and record usage; return its answer or None."""
        expires_at = hit.get("expires_at")
        if expires_at and datetime.utcnow() > expires_at:
            try:
                self.collection.delete_one({"_id": hit["_id"]})
            except Exception:
                pass
            return None

        print(f"💾 Cache hit: '{hit.get('question', '')[:60]}'")

        # Record usage for LFU eviction (frequency first, recency as tiebreaker).
        try:
            self.collection.update_one(
                {"_id": hit["_id"]},
                {"$inc": {"hit_count": 1}, "$set": {"last_used": datetime.utcnow()}},
            )
        except Exception:
            pass

        return hit["answer"]

    # --- Lookup tiers ---

    def lookup_exact(self, question: str) -> str | None:
        """Tier 1: hashed exact match. No embedding, no vector search."""
        try:
            hit = self.collection.find_one({"question_hash": _question_hash(question)})
        except Exception:
            return None
        if not hit:
            return None
        return self._serve(hit)

    def lookup_semantic(self, query_embedding: list[float]) -> str | None:
        """Tier 2: vector search over stored question embeddings."""
        pipeline = [
            {
                "$vectorSearch": {
                    "index": CACHE_INDEX_NAME,
                    "path": "embedding",
                    "queryVector": query_embedding,
                    "numCandidates": 50,
                    "limit": 1,
                }
            },
            {
                "$project": {
                    "question": 1,
                    "answer": 1,
                    "expires_at": 1,
                    "score": {"$meta": "vectorSearchScore"},
                }
            },
        ]

        try:
            results = list(self.collection.aggregate(pipeline))
        except Exception:
            return None

        if not results:
            return None

        hit = results[0]

        # Atlas cosine score = (1 + cosine) / 2
        score_threshold = (1 + CACHE_COSINE_THRESHOLD) / 2
        if hit.get("score", 0) < score_threshold:
            return None

        return self._serve(hit)

    # --- Population ---

    def store(self, question: str, answer: str, embedding: list[float]) -> None:
        """Save a question/answer pair, evicting LFU entries if over capacity.

        Re-asking an already-stored question updates the existing entry
        (refreshing answer, embedding, and TTL) instead of creating a
        duplicate, and preserves the entry's accumulated hit_count.
        """
        now = datetime.utcnow()
        doc = {
            "question": question,
            "question_hash": _question_hash(question),
            "answer": answer,
            "embedding": embedding,
            "created_at": now,
            "expires_at": now + timedelta(days=CACHE_TTL_DAYS),
            "last_used": now,
        }
        try:
            self.collection.update_one(
                {"question_hash": doc["question_hash"]},
                {"$set": doc, "$setOnInsert": {"hit_count": 0}},
                upsert=True,
            )
            self._evict_if_needed()
        except Exception:
            # Cache write failure must never break the chat path.
            pass

    def _evict_if_needed(self) -> None:
        """Keep the collection at or below CACHE_MAX_ENTRIES.

        Eviction policy: least frequently used first (lowest hit_count);
        ties are broken by least recently used (oldest last_used). Expired
        entries are removed first regardless of their hit count.
        """
        total = self.collection.count_documents({})
        if total <= CACHE_MAX_ENTRIES:
            return

        # Remove expired entries first; they are dead weight anyway.
        self.collection.delete_many({"expires_at": {"$lt": datetime.utcnow()}})
        overflow = self.collection.count_documents({}) - CACHE_MAX_ENTRIES
        if overflow <= 0:
            return

        victims = (
            self.collection.find({}, {"_id": 1})
            .sort([("hit_count", 1), ("last_used", 1)])
            .limit(overflow)
        )
        victim_ids = [doc["_id"] for doc in victims]
        if victim_ids:
            self.collection.delete_many({"_id": {"$in": victim_ids}})

    # --- Monitoring ---

    def stats(self) -> dict:
        """Basic cache statistics for monitoring."""
        now = datetime.utcnow()
        return {
            "total_entries": self.collection.count_documents({}),
            "expired_entries": self.collection.count_documents(
                {"expires_at": {"$lt": now}}
            ),
            "max_entries": CACHE_MAX_ENTRIES,
        }

    def clear(self) -> int:
        """Delete every cached entry. Returns the number removed."""
        return self.collection.delete_many({}).deleted_count
