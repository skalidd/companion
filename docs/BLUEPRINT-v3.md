# BLUEPRINT v3 — Companion Memory System
**As-built 2026-10-23, plus target design.** Status: design only, no code changed yet.

---

## Part A — Current state (carried from as-built, corrections applied)

Three jars, one SQLite file, two writers [1]:

| Piece | Role | Runs in |
|---|---|---|
| companion-pipe | Brick 1 capture, Brick 2 profile, Brick 3 recall, Brick 5 honesty | `open-webui` container |
| housekeeping.py | Jar 2 writer: 27B summaries + bge-small embeds → `index_entries` | `systemd --user`, host |
| record.sqlite | `messages` (Jar 1 verbatim) + `index_entries` (Jar 2 labels + 384-d f32 BLOBs) | `companion/data/` |

Current flow: pipe captures every turn → idle >30s → housekeeping claims ≤20 unindexed → `POST http://127.0.0.1:8096` for SUMMARY/KEYWORDS/CONFIDENCE/SALIENCE → bge-small embed (offline, `data/hfcache`) → insert `indexed=1` [1]. Recall searches `index_entries` (7d window, `"think back"` → 90d, 0.7 relevance / 0.3 salience), injects "Remember" at end of message list [1].

Jars 3/3b = `data/profile.md` + `data/prompt.md`, injected as leading system messages by the pipe [1].

**Correction to as-built B1 — root cause now confirmed, not unconfirmed.**
`housekeeping.py` has three inserts into `index_entries`:

| Line | Path | `chat_id`? |
|---|---|---|
| 292 | normal indexed row | yes |
| 315 | retry placeholder (where the old BUGFIX comment landed) | yes |
| 323 | terminal `(skipped: model unavailable)` row | **no** |

So: 8096 refused → `ask_27b` fails → retry placeholder → retries climb → skip insert at 323 → `IntegrityError` → whole batch transaction aborts → nothing commits → counter frozen at 4, never reaches max_retry 5 → spins every 10s forever. 308 errors since 03:56, last clean `batch done` 09:18 [1].

**B1 and B2 are the same bug, not two.** Fix = add `chat_id` to the line-323 insert.

Architecture facts that constrain the target design:
- Bonsai 27B cannot coexist with Qwen 3.8 on this GPU. 24 GB card, 22.2 GB held by Qwen (PID 78145). Zero headroom.
- Host: 91 GB RAM, 22 GB free; Ryzen 9 9955HX3D 16c/32t.
- On disk: `Ternary-Bonsai-27B-PTQ1_0.gguf` (5.5 GB), Qwen3.6-35B-A3B Q4_K_M (20.8 GB), and `ik_llama.cpp` + `llama.cpp-ternary` checkouts.
- **Jar 1 is verbatim and unconditional; only the labels come from a model.** `index_entries` is disposable derived data — 568 messages sit there, re-indexable at will.

---

## Part B — Target design: the answering model does the summarization

**Principle.** The model that generated the text is the model that summarizes it. Indexing follows the model in use instead of being hard-coupled to a port.

### D1 — Stamp the model at capture
Add a nullable `model` column to `messages` (append-only table; nullable-column migration is trivial). The pipe passes `chat_id` today [1]; it also knows the model id as a pipe parameter. Stamp both on every capture.

### D2 — Housekeeping calls Open WebUI, not llama-server
Replace `llama_cpp_api: "http://127.0.0.1:8096"` [1] with the Open WebUI OpenAI-compatible endpoint:

```
http://127.0.0.1:3000/api/v1/chat/completions
Authorization: Bearer <open_webui_token>   # already present in companion.yaml, verified 200
```

Per message: read its `model` column → send as the request's `model` field. "Active model" becomes *the model that actually produced that text*, enforced by data rather than by which server happens to be up.

The summarizer prompt/parse contract is unchanged. Only transport and model selection change. Embedding stays bge-small local — embed quality does not vary with the chat model.

### D3 — Legacy rows
Pre-migration `messages` have `model = NULL`. Two options:
- backfill from Open WebUI chat records (model is recorded per chat), or
- `default_model:` key in yaml for legacy rows.

Recommend backfill; the data exists.

### D4 — Junk-summary policy
Gate stays exactly as you have it: global off, per-model opt-in. Models you don't trust never run through a memory-enabled pipe, so they never get stamped as summarizers either — the write gate and the summary gate collapse into one control.

Residual risk is bounded by design: a bad summary degrades one index row, never the transcript. `index_entries` can be wiped and rebuilt.

### D5 — Failure semantics
If the stamped model isn't loaded when housekeeping runs, the request fails. That's correct behavior: **deferred, not lost** — Jar 1 already holds the text. Needs:
- B1 fix (line 323), or retries never terminate
- backoff instead of 10s hammering when the endpoint is down (extends B6)
- optional: opportunistically re-claim pending messages whenever a trusted model *is* active, so indexing lags during small-model sessions rather than never catching up

### D6 — Guard: recursion
If a message's stamped `model` resolves to the companion pipe itself, refuse or rewrite it. Pipe→pipe is a loop.

---

## Part C — Rejected alternative (recorded so it isn't re-litigated)
**CPU-only Bonsai on 8096.** Viable — `ik_llama.cpp`, `-ngl 0`, 5.5 GB fits in 22 GB headroom, ternary is what ik was built for, zero code change. Rejected in favor of D1/D2: no second server to babysit, no model-choice drift. Keep as fallback if the API path turns out fragile.

---

## Part D — Bugs, updated

| # | Bug | Status |
|---|---|---|
| B1 | Line-323 skip insert missing `chat_id` → crash-loop, frozen retries | **root cause confirmed**, one-line fix pending |
| B4 | yaml `profile:`/`prompt:` point at `config/`, files live in `data/` [1] | trap for next migration |
| B5 | Retrieval config hand-mirrored in three pipe copies [1] | fold into D1 work — single source |
| B6 | No `Environment=COMPL_HOME`, no unit deps on model server [1] | pair with D5 backoff |
| B8 | Open WebUI token plaintext, `-rw-r--r--` [1] | tighten perms before D2 makes it load-bearing |
| B7 | Stale `__pycache__` (3.12/3.13 vs venv 3.14) | cosmetic |

**Orphans:** cleared 2026-10-23 into `Orphaned/` — root-level files in `Orphaned/` with `*.txt` origin notes; `data/db_function.py`, `data/export/`, `data/index/` under `Orphaned/data/` (structure preserved for easy restore). `batch_archive.py` listed in v2 as quarantined — does not exist on disk; nothing to move.

**Still unconfirmed:**
- Which pipe source is canonical — deployed DB function ≠ `data/companion_pipe.py` [1]. Must resolve *before* D1, or the model-stamp goes into the wrong copy.
- Whether `/v1/chat/completions` errors or lazy-loads when the backing llama-server is down. Test before committing.
- Whether a pipe invoking `piped_chat_completion` re-triggers pipe functions (relevant only if we later move summarization fully in-pipe rather than into housekeeping).

**Suggested order:** resolve canonical pipe copy → B1 one-liner → D1 schema+stamp → D2 transport → D5 backoff → B4/B5/B8 cleanup.