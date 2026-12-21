# BLUEPRINT v3.2 — the D2 build (net topology, gate, tolerant reader)
**2026-10-23.** Delta on v3.1. v3.1 stays authoritative for as-built
architecture; this file adds what the D2 implementation needs and corrects
a bad draft of itself written earlier this session.

---

## Correction — this file replaced a bad draft

A first v3.2 draft went to disk before its claims were checked against the
box. It was wrong. Retracted, all of it:

| Draft claimed | Actual (re-verified this session) |
|---|---|
| 8096 up, 27B Bonsai on it (pid 81145) | Nothing on 8096. Listeners: 3000, 8000, 8081, 631, 53, 5355 |
| 590 messages | 586 |
| 85 fat rows, 6 of them unindexed | 87 fat, 81 already indexed=1 — matches v3.1 |
| `models` is a JSON array of strings | Mixed: array of short-name strings **plus** 87 array-of-one-dict rows |
| new bug: models stored as JSON array | Not a bug — the column is already a JSON array |
| `messages` has no `model` column, D1 needs `ALTER TABLE` | Correct outcome, wrong reasoning (see Step 1) |
| 8081 = llama.cpp / ik_llama.cpp | pid 78112 is `python3.12` (Strata) |
| `chats:52` in OWU sqlite | `webui.db` has 17 chats |

**Rule going forward: verify, then write. No more draft-first.**

---

## Net facts (corrects v3.1's assumption)

`ss -ltnp` right now:

```
127.0.0.1:3000            pasta.avx2 pid 79594   ← Open WebUI (podman)
<tailnet-ip>%tailscale0:3000  same process, tailscale iface
0.0.0.0:8000              python     pid 79516
0.0.0.0:8081              python3.12 pid 78112   ← Strata, qwen3.8-flash-next-iq3_s
nothing on 8096
```

Two facts that change D2's shape:

1. **Open WebUI is container-networked.** The `pasta.avx2` process owns :3000,
   not a host process. The publish is explicit, not an accident — full
   command line:
   `pasta --config-net -t 127.0.0.1/3000-3000:8080-8080
   -t <tailnet-ip>/3000-3000:8080-8080 ...`
   So exactly two front-ends exist: host localhost and this box's tailscale
   IP, both → container :8080. (My earlier "pasta default, can change
   silently" phrasing was wrong; it is a declared `-p` mapping.)
2. **Base URL RESOLVED 2026-10-23.** Per the human: the loopback front-end is
   the only one that is guaranteed to be up; a second tailscale IP that used to
   be referenced here belonged to an OLD laptop that has since gone defunct —
   hence the timeouts. `config/companion.yaml` line 5 is now
   `open_webui_base: "http://127.0.0.1:3000"` with a comment recording the
   history. Re-verified after edit:
   `GET /api/v1/chats/list` -> **200** on both front-ends. (Two 401s during
   this session were my own token-extraction bug — a shell scrape swallowed
   the trailing comment into the value; load the token with `yaml.safe_load`,
   never awk. Token itself is fine, 35 chars.)
   No other live file references the defunct IP (grep clean; only Orphaned/
   scripts mention it). Housekeeping is host-native and the pipe can't read
   the yaml at all, so this value is host-side-only by design — D2 transport
   = plain httpx/urllib to 127.0.0.1, no special container plumbing needed.
   This also closes the B11 premise question (was OWU on this box or the old
   laptop? — it is on this box, podman).

**Decision: D2 transport = `open_webui_base` (yaml) + `/api/v1/chat/completions`
+ existing token.** No new config keys.

---

## Step 1 — D1 stamp: correct reasoning this time

`PRAGMA table_info(messages)`:
`id, chat_id, chat_title, parent_id, children_ids, role, content, models,
done, ts, captured_at`. There is no bare `model` column, and D1 does **not**
add one. v3's "add a nullable model column" was superseded: the stamp already
lives in `models`.

D1's real remaining work is entirely on the **reader** side (Step 2).

---

## Step 2 — tolerant reader in housekeeping.py

`models` values, counted over 586 rows (v3.1 numbers, re-confirmed):

| resolved value | count |
|---|---|
| `Bonsai` | 382 |
| `BonsaiTEST` | 166 |
| `qwen3.8-flash-next-iq3_s` | 36 |
| `~/llama.cpp/Ternary-Bonsai-2-27B-PTQ1_0.gguf` | 1 |
| empty array | 1 |

Reader contract:

```python
def resolve_model_id(raw):
    v = json.loads(raw) if raw else []
    if isinstance(v, str): v = [v]
    for el in v:
        if isinstance(el, dict): el = el.get("name") or el.get("id")
        if isinstance(el, str) and el:
            return el
    return None
```

`None` → defer (leave `indexed=0`, bump retries via existing path), never post
a garbage model name. The 87 dict rows are all inside the 528 already-indexed
rows and never hit this path in normal operation — hygiene, not a blocker.

**Gate (D4, as designed):** if the resolved id is not in a
`summarizer_models:` allowlist in the yaml, defer, don't call. The 1 gguf-path
and 1 empty row go through this same gate — no separate skip code needed.

---

## Step 3 — B3: the 18 rows at retries=4/5

Live count, this session: 18 rows at retries=4. **These are loaded on
B1's first run against a live summarizer.** With B1 fixed, one failed cycle
each = 5/5 = terminal skip (an `indexed=1` row that never retries again).

Before starting housekeeping after D2, pick one:
- reset them: `UPDATE index_entries SET retries=0 WHERE indexed=0;`
- or let them burn once deliberately, then `DELETE ... WHERE summary='(skipped: model unavailable)'` to re-queue.

Recommended: reset. They're worth summarizing; the failure was ours, not the
models'.

---

## Step 4 — D5 backoff (unchanged from v3/v3.1 plan)

On endpoint-down or non-allowlisted model: exponential backoff (10s → 30s →
90s, cap ~15 min), not the fixed 10s loop. Pair with B6 unit deps.

---

## Step 5 — B8 perms (before D2 makes the token load-bearing)

`config/companion.yaml` is `-rw-r--r--` and holds the plaintext token.
`chmod 600` it now. Also note: the token is *already* in a world-readable
file today and already used by other code — this is not a new exposure, but
D2 raises the stakes.

---

## Step 6 — B11: stray files in the OWU volume — **DONE 2026-10-23**

The podman volume `_data/` contained:

| file | state |
|---|---|
| `webui.db` (+shm/-wal) | **live** app DB — 102 MB, `function` table (1 fn), 17 chats |
| `webui.sqlite` | 0 bytes, dead |
| `record.sqlite` | 0 bytes — **empty decoy of our jar-1 name** |
| `pipe_new.py` | 18877 bytes, 2026-10-21 — another pipe copy (B10 drift) |

The 0-byte `record.sqlite` was a trap: globbing for `record.sqlite` found two,
one empty. The real jar-1 is `$COMPL_HOME/data/record.sqlite`.

All three dead files **moved to `Orphaned/`** (not deleted, matching the
existing Orphaned/ convention of a `.txt` sidecar with origin + reason +
restore command):

| now at |
|---|
| `Orphaned/owu-volume-record.sqlite` (+ `.txt`) |
| `Orphaned/owu-volume-webui.sqlite` (+ `.txt`) |
| `Orphaned/data/owu-volume-pipe_new.py` (+ `.txt`) |

Verified after the move: the three paths in `_data/` are gone, OWU still
answers 200 on `/health`. `pipe_new.py` (18877 bytes, 13 `def`s, dated
07:59) predates the 12:26 function update — an earlier draft, kept for B10
diffing. Remaining B10 diff targets: canonical `data/companion_pipe.py`
(20122) vs deployed dump (19160) vs this draft (18877).

---

## Order of operations

1. `chmod 600 config/companion.yaml` (B8 — 30 seconds, do it now)
2. Tolerant reader + allowlist gate in housekeeping.py (Steps 2 + D4)
3. Reset the 18 stuck rows (Step 3)
4. D2 transport: swap `llama_cpp_api` call for `open_webui_base` + token,
   per-message model from the column (leave the old key commented, don't
   delete yet)
5. B3 verification run with the 27B or qwen up, watching `logs/events.log`
6. D5 backoff, then B4/B5/B10