# Architecture

Design decisions, in the order they hardened. Most of this exists because
something failed in production first.

## The jars

- **Jar 1 — raw record.** Every chat message, copied from OWU via its read
  API into `record.sqlite` (`messages` table). Immutable log.
- **Jar 2 — the index.** `index_entries` table in the same SQLite file:
  one labelled memory line + keywords + salience + a 384-d float32 vector
  BLOB per indexed message. One file, one backup.
- **Jar 3 — the self.** `data/profile.md`, curated by hand, injected
  verbatim on every turn.

Write path: OWU -> housekeeping -> summarizer -> Jar 2.
Read path: Jar 2 -> pipe -> OWU prompt. The pipe never writes; the
housekeeper never talks to OWU's chat.

## Why a pinned summarizer

Early builds reused whatever model was loaded as the compactor. Each model
answers the summarizer prompt differently, and a general-purpose chat model
will happily write chain-of-thought into memory rows. Result: hundreds of
junk index rows. The pin (one port, one alias, one small model, thinking
off) plus a hard failure when it's missing is deliberate: loud and
recoverable beats silent and polluted.

The model itself: `schneewolflabs/Compactor-Qwen3.5-4B` (Q4_K_M GGUF),
fine-tuned for context compaction. Benchmarked against the
served chat model on the same prompts: higher parse rate on the labelled
format, fewer output tokens, and CPU-only at zero VRAM versus the chat
model's GPU footprint. A task-tuned small model is not a downgrade here;
it is the point.

Keep it on CPU even if you have VRAM to spare. A Q4 4B is a few GB; on a
24 GB card that is a few GB your main model would rather spend on context, and
a 4B prompt pass of this size finishes fast enough on 8 threads that the
difference doesn't matter. VRAM is the constrained resource in nearly every
local stack; system RAM almost never is. Offloading the summarizer is the
wrong direction to optimize in.

`resolve_summarizer()` validates `model_path` against `GET /models`. That
comparison is why the yaml holds an *alias string*, not a `.gguf` path —
a path can never match, and the mismatch degrades silently.

## Retrieval (Brick 4)

No decay curve, no half-life. Recency gate (7-day window; the user's
trigger phrase widens it to 90 for one turn) + score:

    score = 0.7 * (0.5 * cosine + 0.5 * keyword overlap) + 0.3 * salience

Embeddings: bge-small-en-v1.5, local, cached per process. The weights
(0.7/0.3, 0.5/0.5) were tuned against retrieval probes, not theory.

## The research loop (Brick 6, "The Verify")

Memory handles stable, personal facts. Volatile technical facts — versions,
releases, pricing, "does X support Y now" — decay faster than any memory
window covers, and a model answering from weights confidently states the
cutoff-era answer. The research loop closes that gap without a schedule:

- **Write side** is an on-demand skill (`skills/companion-research.md`):
  a named subject ("research X") or a bare sweep over the last 24h of
  summaries. It files ONE dated markdown doc per topic into a `research`
  knowledge base (`tools/kb_upload.sh`) and upserts one row into the
  `research_entries` table (`tools/research_row.py`), carrying topic,
  claim, `as_of_date`, keywords, and a bge vector. `--as-of` is mandatory —
  the script refuses a research note without a date, because an undated
  claim is indistinguishable from a confabulation.
- **Read side** is Brick 6 in the pipe: it scores the live user message
  against `research_entries` (same blend as Brick 4, with a higher
  relevance floor: a spurious check is cheap, a missed gap is not) and
  injects at most two dated pointers, e.g.
  `[verify] llama.cpp quants (researched 2026-11-16; your weights likely
  predate it). Finding: ... For detail, call view_file(file_id=...)`.
  Pointer only, never the doc body — the model fetches the full doc on
  demand via OWU's KB tools.

The injected claim is sliced to fit a per-turn character budget
(`verify_line_max_chars`, 700) and truncation is silent, so the skill
writes claims to ≤490 chars with caveats early, not last. Stale rows are
listed, never deleted; superseded docs are re-pointed BEFORE the old KB
doc is removed, because OWU keeps superseded docs live in semantic search.

There is deliberately no schedule: a nightly sweep cannot predict tomorrow's
topic, so topic selection moved to the human (or a 24h sweep of what actually
came up). An earlier nightly automation was deleted on exactly that grounds.

## Compaction (OWU built-in, tuned)

OWU's context compaction folds old turns into a rolling snapshot. The
stock template broke on this stack in two ways, both fixed in
`config/compaction-prompt.txt`:
1. templates without real message placeholders produce empty summaries;
2. thinking-capable models leak their reasoning trace into the summary
   unless `enable_thinking: false` is set in the request.

Verify compaction against the wire (packet capture or the `ctx` viewer),
never against the UI.

## Honesty rules (Brick 5)

`data/prompt.md` bounds confabulation: the model may answer only from the
conversation in front of it or the Remember block; anything else is "I
don't have that in front of me." This is a prompt, not a hack — edit it to
your voice, keep the three-source enumeration.

## Cost reality

In measured requests, tool schemas can be ~77% of the outgoing prompt body
while retained history is small. If you hit context limits, profile the
request (Content-Length + a capture) before blaming the memory system.

## Failure modes and guards

| Failure | Guard |
|---|---|
| summarizer down -> silent fallback -> junk rows | pinned port/alias, hard raise, row stays `indexed=0` and retries |
| reasoning trace in summaries | `summarize_thinking: false` + `--jinja` |
| empty compaction summary | template with placeholders, verified on the wire |
| profile/prompt drift between disk and OWU function | pipe reads files at request time; one deployed copy, hashed |
| DR amnesia (pipe lost with OWU reinstall) | pipe kept as a file; README says re-register |
| embedder load fails once -> retrieval dead for the whole process | failure caches only a timestamp; retry after a cooldown, never a poisoned result |
| stale research fact injected confidently | claims carry `as_of_date` + "your weights likely predate it"; window gate (`verify_window_days`) |
| function edit fails to load -> OWU auto-disables it | compile before saving; hot-swap is by content hash, no restart needed |
