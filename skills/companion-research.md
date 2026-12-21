---
name: Companion Research
description: Research volatile, cutoff-prone facts on demand and file dated notes into the OWU "research" KB + research_entries table, so the pipe's Brick 6 [verify] block can inject a correction later. Use when the user names a subject to research ("research X", "look up", "check what's current on"), when /research is invoked, or when asked to run the research sweep / refresh / audit the research table. Replaces the deleted nightly automation; the subject may be chosen by the user or picked from the last 24h of summaries.
---

# Companion Research

Write side of the research loop. The read side is **Brick 6 in the pipe** (`_verify` in the pipe): it scores the live user message against
`research_entries` and injects `[verify] <topic> (researched <date>...). Finding: ... Answer
from this, not from memory.` Injection is involuntary and already works. This skill only
decides **what gets researched and filed**. There is no schedule anymore — the nightly
automation was deleted 2026-11-16 because it could not predict tomorrow's topic.

## Entry points

- **`/research <subject>`** — OWU slash command (prompt id `5a4d962f-bdbf-4a64-9d64-670405cf8c53`,
  command `research`). Expansion is **client-side**, in the composer, before the request is sent,
  so the pipe/filters see the expanded instruction and Brick 4/6 score it like any user text.
  Research exactly the named subject.
- **Named subject in plain chat** ("research X", "look up Y") — same, no topic selection.
- **Bare "run the research sweep"**, or `/research` **with no subject typed** — pick topics from
  the last 24h, tech/AI only (next section).

## Boundary

| Target | Touch? |
|---|---|
| `~/companion/data/research/*.md` (doc files) | YES — write |
| OWU KB `research` (`7081c07d-…`) via `tools/kb_upload.sh` | YES — upload |
| `research_entries` table via `tools/research_row.py` | YES — upsert |
| OWU **notes** (`write_note`) | NO — staging-only at best. Staged notes go stale and duplicate the real files. Write the .md directly. |
| `companion_pipe.py`, `config/companion.yaml`, `profile.md`, `prompt.md` | **NO** — never edit. Knob changes are a human decision. |
| Jar 1 `messages` / Jar 2 `index_entries` | READ only. Never write or curate. |

## Scope

Ruling (user, 2026-11-16, reaffirmed): research stays inside **general technology, computer
hardware, and AI**. Trucking/OTR-domain topics are out of the research KB for now. Keep **one**
KB (`research`) for everything — do not split into topical KBs at this size.

**Default subject (user, 2026-11-16):** "If I don't specify a subject, make it tech/AI." So an
unspecified `/research` is NOT a licence to invent a topic from chat history — it means pick a
volatile **tech/hardware/AI** subject (the sweep in "Verb: what to research" is already limited
that way). Trucking/OTR never becomes the fallback, even if the last 24h of summaries is full
of it.

## Stale docs — the supersede rule

Every KB doc OWU ingests gets its own Chroma collection (`file-<uuid>`) under
`vector_db/chroma.sqlite3`, so **superseded docs stay live semantic-search fuel** even after the
row points elsewhere. The model's own `query_knowledge_files` does not consult
`research_entries`; it can serve a stale doc as if current (observed: the orphan 2026-11-14
llama.cpp doc scored 0.61 on a generic query).

On re-research the safe order is: **upload new doc → upsert row with the new file_id → delete
the old KB doc.** Never leave two docs for one topic in the KB. Do not delete before
re-pointing: a dangling `kb_file_id` makes the injected `view_file` call fail.

Note: OWU **notes** are NOT embedded (no note-prefixed Chroma collection), so stray notes are
clutter only, not retrieval noise. KB docs are the ones that pollute search.

**API route shapes (verified in the v0.13.3 routers, 2026-11-16):** OWU is not REST-style here.
- Delete a note: `DELETE /api/v1/notes/{id}/delete` (plain `DELETE /notes/{id}` → 405).
- Remove a doc from a KB (and its embeddings + file): `POST /api/v1/knowledge/{kb}/file/remove?delete_file=true` body `{"file_id": "<id>"}`. `delete_file=false` keeps the file and only unlinks it.
- Update a skill via API: `POST /api/v1/skills/id/{skill_id}/update` with a `SkillForm` body — **required: `id`, `name`** (plus `content` or `operations`, optional `expected_version_id`, `commit_message`, `description`). Omitting `id`/`name` → 422 `Field required`. Never retype the SKILL.md in a tool call: fetch it, patch on disk, POST with `--data @file`.
- List is `GET /api/v1/skills/`; single fetch is `GET /api/v1/skills/id/{id}` (the bare `/skills/{id}` form returns SPA HTML, not JSON). Same `/id/` + verb-suffix pattern across these routers.

## Verb: what to research

**If the user named a subject** → research exactly that. Skip topic selection entirely.
This is the main path and the whole reason the schedule was replaced: the human knows what
they're about to work on.

**If no subject is given** (bare "run the research sweep") → pick from the last 24 hours:

```
sqlite3 ~/companion/data/record.sqlite "SELECT m.captured_at, ie.salience, \
  substr(replace(ie.summary,char(10),' '),1,300), ie.keywords \
  FROM index_entries ie JOIN messages m ON m.id=ie.message_id \
  WHERE ie.indexed=1 AND m.captured_at >= datetime('now','-1 day') \
  ORDER BY m.captured_at DESC"
```

Prefer `salience=high`. **Skip self-referential rows** — summaries about the research loop,
the pipe, memory curation, or this skill are meta-chatter, not volatile facts.

Then always read existing rows first so work isn't duplicated:

```
sqlite3 ~/companion/data/record.sqlite \
  "SELECT topic, as_of_date, status FROM research_entries ORDER BY as_of_date DESC"
```

Cap at **3 topics**. A topic qualifies only if BOTH:
- **VOLATILE** — version-specific or recent: llama.cpp/GGUF builds & quants, OWU releases &
  filter surface, Strata, model releases, drivers/kernel/podman, library APIs, pricing,
  product status.
- **Actually came up recently**, or is a **standing dependency** of the companion project.

Stable stuff (Linux concepts, plain Python, config facts already in memory) is out.
**Nothing qualifying → do nothing and say so. That is a successful run.** Say which candidates
were skipped as duplicates and why.

## Procedure

**0. Check the clock first.** `date -u +%F`. Doc filenames, `as_of`, and the report all use
today's UTC date. Do not trust a date remembered from earlier context — the host clock is UTC
and correct; `captured_at` lag is just idle time, not a timezone offset.

**1. Research** with `query_gemini`, `model=flash-lite`, `thinking_level=low`. Escalate to
`argon`/`high` only for a genuinely hard question. Ask for current versions, dates, and
citations, and instruct it to say "not verified" rather than guess. Cost is trivial
(a topic ran 1.6–5.9¢) — do not economize by answering from weights.

**2. Second-source anything load-bearing**, and be skeptical of the tool:
- **flash-lite confabulates versions.** Documented case: it asserted llama.cpp "v1.0.0 stable,
  2026-11-13" plus v0.9.0/v0.8.0 and built a SemVer-transition story on it. No such tags exist
  — llama.cpp is still **b-numbered**. It conflated bundled **ggml** (0.26.0) with llama.cpp
  tags. Read the actual releases page before stating any version.
- Version/tag claims → open the GitHub releases page (`fetch_url`). Model availability → the HF
  repo page. An `query_gemini` answer alone is a **lead**, not verification.
- Anything you could not open a page for gets written as **"not verified"** in the doc, in those
  words. Never launder a search snippet into a fact.

**3. Write ONE doc** — `~/companion/data/research/research-YYYY-MM-DD-<slug>.md`
(lowercase hyphenated slug):

```
# <Topic>
as_of: YYYY-MM-DD
sources: <space-separated URLs>
```
then bullets of load-bearing facts, each tied to a source. Under ~40 lines. Facts only, with a
**Still UNVERIFIED** section listing claims carried over unchecked — that section is often the
most valuable part of the doc.

**4. Upload:** `~/companion/tools/kb_upload.sh <path>` → prints `<file_id> <kb_id>`.
Polls until processing completes (~40s typical). On failure, note it and move on; do not
hand-roll the API.

**5. Upsert the row** (needs the venv; `topic` is UNIQUE so re-researching overwrites in place,
including `keywords`):

```
~/companion/.venv/bin/python ~/companion/tools/research_row.py \
  --topic "<Topic>" --claim "<see budget below>" \
  --as-of YYYY-MM-DD --urls "<url1>\n<url2>" \
  --keywords "<comma,separated>" \
  --doc-title research-YYYY-MM-DD-<slug> --file-id "<file_id>"
```
`--as-of` is mandatory; the script refuses without it (that gate is deliberate).
`--urls` is accepted but undocumented. Give **each row its own relevant** `--keywords` — the
field is overwritten wholesale, so a copy-pasted shared list silently degrades that row's
keyword half of the Brick 6 blend.

### Claim budget — this is the part that bites

The claim is what gets **injected**, and Brick 6 slices it to fit:

```
budget = verify_line_max_chars(700) - len(head) - len(tail) - 14
  head = "N. [verify] <topic> (researched <as_of>; your weights likely predate it)."
  tail = 'For detail, call view_file(file_id="<uuid>").'
```

Long topic names and long UUIDs shrink the budget; in practice it lands **495–513 chars**.
Truncation is **silent** and cuts the **end** — so the tail of the claim is the first thing
lost, which is usually the unverified-caveat or the "re-check before asserting" instruction.
Write the claim to **≤490 chars** with the caveat early, not last. Check after upserting:

```
~/companion/.venv/bin/python - <<'PY'
import sqlite3
con=sqlite3.connect(os.path.expanduser("~/companion/data/record.sqlite"))
for t,c,a,f in con.execute("SELECT topic,claim,as_of_date,kb_file_id FROM research_entries"):
    head="1. [verify] "+t+" (researched "+(a or "?")+"; your weights likely predate it)."
    tail='For detail, call view_file(file_id="'+str(f)+'").'
    b=700-len(head)-len(tail)-14; n=len((c or "").strip())
    print(f"{'OVER' if n>b else 'ok  '} {n:4d}/{b:4d} {t}")
PY
```

Write the claim as a standalone finding a cold model can act on, not as notes to yourself.
Full detail belongs in the doc, reachable via the `view_file` call.

**6. Verify:**
```
sqlite3 ~/companion/data/record.sqlite "SELECT topic,as_of_date,status,LENGTH(vectors),kb_doc_title \
  FROM research_entries WHERE topic='<Topic>'"
```
`vectors` must be a non-zero multiple of 4 (384 × float32 = **1536 bytes**).

**7. Maintenance** — list stale rows, report only, never delete:
```
sqlite3 ~/companion/data/record.sqlite "SELECT topic,as_of_date FROM research_entries \
  WHERE as_of_date < date('now','-18 months')"
```
Known wart: **one global `verify_window_days: 400`** for rows with different half-lives.
Pricing decays in **weeks**, releases in months, model lineage in ~a year. A price row can
inject as confident guidance a year later. Until per-row decay exists, say so in the claim and
flag short-lived rows in the report.

## Report

One line per topic: topic / as_of / doc title / file_id / claim-vs-budget check. Then failures,
and anything still unverified. Terse. **Never paste the doc body into chat.**

## Gotchas

- `research_row.py` loads offline bge-small from `data/hfcache` and must use the same snapshot
  glob as `housekeeping.py`/the pipe, or vectors won't match what the chat side scores.
- `research_entries` has no `captured_at`; use `as_of_date`. `ts` in `messages` is mostly NULL —
  filter on `captured_at`.
- A topic can already have a row under a slightly different name; `topic` is UNIQUE but not
  fuzzy-matched. Check the existing listing before inventing a new topic string, and reuse the
  existing one so the row updates instead of forking.
- Deleting a KB doc does not clear the row's `kb_file_id`; a dangling id makes the injected
  `view_file` call fail. Re-upload before re-pointing.
- Slash-command placeholder syntax `{{name | text:required}}` is **unverified** for this OWU
  version. The `/research` command deliberately uses no placeholder — the subject is the free
  text the user types after it.
