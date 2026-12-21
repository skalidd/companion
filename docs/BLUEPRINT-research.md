# BLUEPRINT — Research Thread System (companion v4)

Status: design complete, verified 2026-11-14, not yet built.
Goal: fix the "model moves forward without thinking to check" failure by
injecting a tiny dated *trigger* when the live turn touches a volatile topic,
backed by nightly web research filed into an OWU knowledge base.

Design decisions settled during brainstorm (do not relitigate):
- Mine companion summaries (index_entries), NOT raw chats. No view_chat bloat.
- No belief-probe step. Strategic prompt + source publication dates do the
  gap detection. Anything within ~12 months of any cutoff is tail-weak and
  defaults to "needs a thread."
- Research notes NEVER ride inside the Remember block. Opposite semantics:
  Remember = "this happened, treat as true"; Verify = "you may be wrong now,
  go check." Separate brick, separate header.
- Inject the pointer only, never the doc body. The doc is fetched on demand
  by OWU's built-in knowledge tools (already registered, sweep all KBs).
- Volatility classifier gates what gets researched at all. Stable facts
  (how GGUF works) never enter the KB; version/release/pricing/"does X
  support Y now" facts do.

## Verified environment (2026-11-14)

- OWU 0.12.3 (package.json in container), podman container `open-webui`,
  uvicorn :8080 inside, host-published 127.0.0.1:3000 (pasta). 8080 on host
  is the compactor/pipe side, NOT OWU.
- API base + key already in config/companion.yaml:
  http://127.0.0.1:3000, token in config (verified 200 on /api/v1/knowledge/).
- Upload chain smoke-tested end to end and torn down:
  1. POST /api/v1/knowledge/create          {"name","description"} -> 200, id
  2. POST /api/v1/files/  (multipart "file") -> 200, file id, data.status=pending
  3. poll GET /api/v1/files/{id} until data.status != pending (NOT yet proven
     necessary; file/add succeeded in smoke, but semantic search showed 0
     hits 8 s later — poll to be safe, verify in acceptance)
  4. POST /api/v1/knowledge/{kb_id}/file/add {"file_id"} -> 200
  teardown: DELETE /api/v1/knowledge/{kb_id}/delete -> true
            DELETE /api/v1/files/{file_id} -> ok
- knowledge table exists; currently ZERO knowledge rows -> create the
  dedicated `research` KB as part of P0.
- Pipe (_deployed_dump/companion_pipe.py): _retrieve_memory encodes ONE query
  vector (bge-small-en-v1.5, 384d, offline from data/hfcache), scores
  0.5*cosine + 0.5*keyword over index_entries, window-gates by captured_at,
  appends stable-id system message at END of messages (byte-stable prefix
  protects llama.cpp prefix cache). MEMORY_ID block dropped/re-added each
  turn. All failures swallowed.
- housekeeping.py has encode() (~line 131) and vector_to_blob() (~141) —
  copy for the research-row writer. Same model, same hfcache, same blob
  format as the pipe expects.
- OWU native automation table exists; create via the create_automation tool.
  Runs a prompt in a fresh OWU chat daily on the chat model with the normal
  tool set.

## Architecture

Jar 4 — "the ledger": table `research_entries` inside record.sqlite
(one file, one backup, same as everything else):

    CREATE TABLE IF NOT EXISTS research_entries (
      id          TEXT PRIMARY KEY,          -- uuid
      topic       TEXT NOT NULL,             -- canonical lowercase topic key
      claim       TEXT NOT NULL,             -- one-line: what is current, as of when
      as_of_date  TEXT NOT NULL,             -- date the SOURCES support the claim (YYYY-MM-DD)
      source_urls TEXT,                      -- newline-separated
      kb_file_id  TEXT,                      -- OWU file id inside the research KB
      kb_doc_title TEXT,                     -- "research-YYYY-MM-DD-<slug>" (tool lookup key)
      keywords    TEXT,
      vectors     BLOB,                      -- bge-small of claim+topic+keywords
      status      TEXT NOT NULL DEFAULT 'active',   -- active | retired
      created_at  TEXT DEFAULT (datetime('now')),
      updated_at  TEXT,
      UNIQUE(topic)
    );

One row per TOPIC (not per day): re-research replaces the row and re-uploads a
new doc; the doc title carries the date, the row carries the newest as_of.
UNIQUE(topic) is the dedupe that stops the same gap being filed every day.

### Flow A — nightly (OWU automation, created via create_automation tool)

Prompt skeleton (the automation chat runs with normal tools: terminal,
search_web, fetch_url, query_gemini):

1. Read yesterday's rows:
   sqlite3 record.sqlite "SELECT chat_title,summary,keywords FROM
   index_entries WHERE created_at >= datetime('now','-1 day')" — read-only.
2. Extract named volatile entities: tools/projects/repos/versions in the
   user's working domain (llama.cpp, llama-swap, OWU, quant builds, TTS/STT
   stacks, drivers, kernels...). DISCARD process-narration summaries with no
   researchable entity. DISCARD stable facts.
3. Dedupe: skip topic if research_entries already has it AND as_of_date is
   within 30 days. Re-queue (not re-file) topics older than 90 days only if
   the chat touched them again.
4. Cap: max 3 topics/night, most-touched first. If nothing survives: log
   "no research topics today" to the KB? No — just end. Empty output is valid.
5. For each topic: search_web + fetch_url (a few), then query_gemini
   (flash-lite, low) to cross-check and pin PUBLICATION DATES. Record claim
   ONLY with an as-of date and source links. No date => no entry.
6. Write doc: companion/data/research/research-YYYY-MM-DD-<slug>.md, format:

       # research-YYYY-MM-DD: <topic>
       Claim: <one line> (current as of <source date>)
       ## What changed
       <bullets, each with date + link>
       ## Sources
       - <url> (published <date>)

7. Upload via the verified chain (helper script, below), then upsert the
   research_entries row with embedding (helper script, below).

### Flow B — injection (pipe change, Brick 6 "Verify")

In _retrieve_memory (or a sibling called from it), after the query vector is
already computed:

- Query research_entries WHERE status='active'.
- Score = same hybrid (cosine of stored vector + keyword overlap against
  claim+keywords). Reuse the query vector — zero extra encode cost.
- Recency gate on as_of_date, INVERTED from memory: claim dated within
  RESEARCH.window_days (default 400) injects; older rows are reference-only
  (no injection, still fetchable by title). Age of the FILE is irrelevant.
- Threshold: same blend but higher floor than memory (a false verify-trigger
  costs one wasted check; a missed one costs a confident wrong answer).
  Start: relevance >= 0.45.
- Max 2 lines, deduped by topic, each ~40 tokens:

      [verify] llama.cpp quant builds — current as of 2026-11-03, likely past
      your training cutoff. Check versions before asserting (KB doc:
      research-2026-11-14-llama-cpp-quants).

- Append inside the SAME trailing system message as Remember, under its own
  header `## Verify (research notes)` — one synthetic message, stable id,
  still at END of messages. Prefix-cache behavior unchanged. If Remember
  produced nothing this turn, still emit the message when Verify has hits
  (separate condition, same placement rule).
- Log line: [companion:verify] n hit(s) | topics...

Cost model: 0 tokens when no topic matches; ~40–90 tokens on hit turns only.
Tool schemas are ~36 KB/turn today; a gated 2-line brick is noise.

### Flow C — follow-through (already built, no work)

Model sees the verify line -> calls built-in search_knowledge_files /
view_knowledge_file with the doc title -> reads the doc -> does a LIVE
query_gemini/fetch before asserting (the line says to). The doc is the thread,
not the answer. Docs may stay thin; that's fine.

## Helper scripts (host side, new files)

- tools/kb_upload.sh KB_ID FILEPATH -> prints file_id. curl chain above with
  status-poll loop (GET /files/{id} until data.status completed/processed,
  10 s timeout x 6). Reads base+token from companion.yaml.
- tools/research_row.py TOPIC CLAIM AS_OF URLS KEYWORDS DOC_TITLE ->
  embeds claim+topic+keywords with housekeeping's embedder path (offline
  bge-small from data/hfcache), vector_to_blob format, upserts the row.
  Refuses entries without an as_of date.
Both exit nonzero on failure; the automation prompt treats failure as "skip
entry, note it in the run", never retries mid-run.

## Config additions (companion.yaml, flat keys the pipe can read)

    research_kb_id: "<id from P0>"
    # pipe RETRIEVAL dict gains:
    #   verify_window_days: 400, verify_min_relevance: 0.45, verify_max: 2

## Pipe deployment mechanics

The live pipe is the OWU function row; _deployed_dump/companion_pipe.py is
its dump. Edit flow that already works: edit -> push via OWU function API ->
re-dump -> ctx --stack shows CONFIG DRIFT if out of sync. Keep that ritual;
Brick 6 ships the same way.

## Phases

P0  Create the persistent `research` KB via API (name: "research",
    description: nightly web-research notes; verify-then-check file/add
    status-poll behavior with one doc). Write kb_research_id into yaml.
    Accept: doc visible in UI; THIS chat's built-in knowledge tools find it
    by title.  <-- the one smoke-test loose end to close
P1  Schema + helper scripts. Accept: manual insert of one seeded entry
    (e.g. "llama.cpp quant builds") shows correct vector round-trip.
P2  Pipe Brick 6. Accept: ctx --render shows the Verify block for a seeded
    entry when the turn mentions the topic; shows NOTHING (byte-identical
    prompt) when it doesn't; prefix cache still warm (no f_keep cliff).
P3  Automation. Create via create_automation, daily DTSTART ~05:00 local
    (idle window; housekeeping summarizer has already chewed the day's
    chats by then — index_entries max(created_at) confirms). Accept: one
    real night produces 0–3 rows + docs.
P4  One week observation. Tune verify_min_relevance/window. Add ctx --verify
    (render what Brick 6 would inject this turn, mirroring --render).

## Failure modes & mitigations

- Pipe writer/reader contention: host writes vs container reads on WAL
  record.sqlite. Keep transactions < 50 ms, single INSERT per row; house-
  keeping already does this pattern against the same file.
- Embedder drift: research_row.py must load the exact snapshot dir the pipe
  loads (data/hfcache/models--BAAI--bge-small-en-v1.5). research_row.py
  refuses to run if the snapshot path differs from the pipe's glob.
- Stale docs: topic row re-research replaces file? No — add new dated file,
  mark old file_id for removal via /{id}/file/remove; row always points at
  the newest doc. Old dated docs accumulate in KB = audit trail, harmless
  (semantic hits go to newest because claim text embeds the date).
  Cap audit trail at 5 files/topic; older removed.
- Automation model confabulates a claim with no source: prompt rule "no
  source URL + date => no entry", and research_row.py hard-refuses missing
  as_of.
- Injection nag (false positive): costs one unnecessary query_gemini (~5c).
  Accepted by design; asymmetric error costs (missed gap >> spurious check).

## Explicitly NOT in scope (v1)

- Belief probes / gap verification against weights.
- "Out of date" detection in summaries (only fresh entities mined).
- Auto-expiry UI, decay curves per salience. status='retired' is manual.
- Anything touching OWU source, patches, or the built-in RAG path.