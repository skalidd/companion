#!/usr/bin/env python3
"""research_row.py — upsert one research_entries row with a bge vector.

Usage:
  research_row.py --topic TOPIC --claim CLAIM --as-of YYYY-MM-DD \
      --urls "url1\nurl2" --keywords "kw1,kw2" --doc-title research-YYYY-MM-DD-slug \
      [--file-id FID]

Embeds topic+claim+keywords with the exact same embedder path housekeeping.py
uses (offline bge-small from data/hfcache) and the same float32 little-endian
blob format the pipe reads. Hard-refuses a missing/invalid --as-of: no date,
no entry. Run with companion's .venv python (has sentence-transformers).
"""
import argparse
import datetime
import glob
import os
import re
import sqlite3
import sys
import uuid

COMPANION = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG = os.path.join(COMPANION, "config", "companion.yaml")
DB_PATH = os.path.join(COMPANION, "data", "record.sqlite")
HF_HOME = os.path.join(COMPANION, "data", "hfcache")


def cfg_get(key):
    try:
        with open(CONFIG, encoding="utf-8") as f:
            for line in f:
                m = re.match(r"^%s:\s*\"?([^\"#\n]*)" % re.escape(key), line)
                if m:
                    return m.group(1).strip()
    except Exception:
        pass
    return None


def load_embedder():
    for k, v in {"HF_HOME": HF_HOME, "HF_HUB_OFFLINE": "1",
                 "TRANSFORMERS_OFFLINE": "1", "TOKENIZERS_PARALLELISM": "false"}.items():
        os.environ.setdefault(k, v)
    # Same snapshot-glob load path as housekeeping.Embedder / the pipe: drift
    # here means vectors that don't match what the chat side scores.
    repo_dir = os.path.join(HF_HOME, "models--BAAI--bge-small-en-v1.5")
    if not os.path.isdir(repo_dir):
        sys.exit("research_row: bge snapshot dir missing: %s" % repo_dir)
    snap_root = os.path.join(repo_dir, "snapshots")
    cands = sorted(glob.glob(os.path.join(snap_root, "*"))) if os.path.isdir(snap_root) else []
    cands.append(repo_dir)
    from sentence_transformers import SentenceTransformer
    last = None
    for c in cands:
        try:
            return SentenceTransformer(c, local_files_only=True)
        except Exception as e:
            last = e
    sys.exit("research_row: bge load failed from all candidates: %s" % last)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--topic", required=True)
    ap.add_argument("--claim", required=True)
    ap.add_argument("--as-of", required=True, dest="as_of")
    ap.add_argument("--urls", default="")
    ap.add_argument("--keywords", default="")
    ap.add_argument("--doc-title", default="", dest="doc_title")
    ap.add_argument("--file-id", default="", dest="file_id")
    args = ap.parse_args()

    # No date => no entry. This is the anti-confabulation gate; enforce it in
    # code, not just the automation prompt.
    try:
        datetime.date.fromisoformat(args.as_of)
    except ValueError:
        sys.exit("research_row: --as-of must be YYYY-MM-DD (got %r); refusing" % args.as_of)

    topic = args.topic.strip().lower()
    if not topic or not args.claim.strip():
        sys.exit("research_row: empty topic/claim; refusing")

    embed_text = "%s\n%s\n%s" % (topic, args.claim.strip(), args.keywords.strip())
    model = load_embedder()
    vec = model.encode([embed_text], convert_to_numpy=True, normalize_embeddings=True)
    blob = vec.astype("float32").tobytes()  # float32 LE, same as vector_to_blob()

    rid = str(uuid.uuid4())
    con = sqlite3.connect(DB_PATH, timeout=10)
    try:
        con.execute(
            "INSERT INTO research_entries (id,topic,claim,as_of_date,source_urls,"
            " kb_file_id,kb_doc_title,keywords,vectors,status,updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,'active',datetime('now'))"
            " ON CONFLICT(topic) DO UPDATE SET"
            "   claim=excluded.claim, as_of_date=excluded.as_of_date,"
            "   source_urls=excluded.source_urls, kb_file_id=excluded.kb_file_id,"
            "   kb_doc_title=excluded.kb_doc_title, keywords=excluded.keywords,"
            "   vectors=excluded.vectors, status='active', updated_at=datetime('now')",
            (rid, topic, args.claim.strip(), args.as_of, args.urls.strip(),
             args.file_id.strip(), args.doc_title.strip(), args.keywords.strip(), blob),
        )
        con.commit()
    finally:
        con.close()
    print("research_row: upserted topic=%r as_of=%s vec_bytes=%d" % (topic, args.as_of, len(blob)))


if __name__ == "__main__":
    main()
