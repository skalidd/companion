# Personal AI Companion — v2 Blueprint + Status
# updated 2026-10-21 | Open WebUI 12.3

## One-line principle
No state lives in a context window as source of truth. State lives on disk in one folder: `$COMPL_HOME` (`~/companion/` by default). The context window is only a view. The build recovers from disk, never from a chat.

---

## What changed since last update (2026-10-16)
- **Brick 5 (honesty) built and LIVE (2026-10-21):** new `data/prompt.md` (honesty/voice rules) injected as a leading system message right after the profile — a third stable system line. Added `HONEST_ID = "companion-honesty-rules"` and `_inject_honesty(body)`; both skipped by Jar-1 capture. Content-keyed cache means no restart needed (verified in 12.3 `utils/plugin.py`: `get_function_module_from_cache` re-reads `content` from the DB each request and only reuses the cached module if it equals the DB content). Pipe now emits `[0]=profile, [1]=honesty, [2..n]=conversation, [n+1]=Remember`. NOTE: first build had a dead-code bug — `_inject_honesty` did `return f.read().strip()` before the `msgs.insert(1, …)`, so the honesty line was never injected. Fixed 2026-10-21 by assigning to `text` + `if not text: return` guard; re-run confirmed `[1]=companion-honesty-rules` present. Final MD5 `78bce40b5ba095a59b551cbabfa78eb5` (disk==DB, 18,879 B).
- **Retrieval injection position changed:** was `msgs.insert(1, ...)` (index 1, right after profile). Now `msgs.append(...)` — the `Remember` system message is injected at the **end** of the message list, after the full conversation, closest to the generation point. Better for prefill; the model weights recent tokens more heavily for instruction-following. Applied to both the on-disk source file and the WebUI function row (`content` column, 17,240 bytes).
- **Housekeeping restored:** the unit file was missing (deleted at some point). Recreated at `~/.config/systemd/user/companion-housekeeping.service`. Now `active (running)`. PID varies per start. bge loaded, claiming 20 at a time, retries valve working.
- **Container mount layout fixed:** the open-webui container no longer bind-mounts `$COMPL_HOME/data`. Fixed with a symlink inside the container: `$COMPL_HOME/data → /host/<host-path>/data`. Pipe default path now resolves to the real shared DB.
- **WebUI version:** 12.3 (was v0.11.4 in prior doc).

---

## The three jars (the memory system, exactly)

| Jar | Name | What it holds | Written by | Truth status |
|-----|------|---------------|------------|--------------|
| 1 | The Record | Every user/assistant message, word-for-word, timestamped, unique ID, speaker label → `record.sqlite` → `messages` | Pipe function only. No AI. | Source of truth. Never summarized/rewritten/deleted. |
| 2 | The Index | Per-exchange labels in `index_entries`: summary, keywords, confidence (0–1), salience (high/med/low), vectors BLOB (384-dim bge-small), pointer to `message_id`/`chat_id`, plus `indexed` flag + `retries` | `housekeeping.py` during idle windows | Disposable by design. Rebuildable from Jar 1 in one pass. |
| 3 | The Self | Short durable facts about the user, plain text at `data/profile.md`. Loaded into the system prompt at the **top** of every session via the pipe | Never by housekeeping. Human-curated. | The one thing allowed in the context window. Small on purpose. Transient facts live in Jar 1/2 and surface by recency. |

---

## How the two runtime parts work

### Pipe function (Open WebUI "filter", id `probe`, name `companion_pipe`)
Runs on every chat completion for models with `filterIds=["probe"]`.

**`inlet(body)`** — order of operations:
1. `_ensure_table()` — CREATE TABLE IF NOT EXISTS (idempotent)
2. `_append_messages()` — diff incoming messages vs Jar 1, INSERT OR IGNORE new ones (capture)
3. `_inject_profile(body)` — prepend Jar 3 profile.md as `msgs[0]` (stable id `companion-self-profile`, never written to Jar 1)
4. `_inject_honesty(body)` — prepend Jar 3b data/prompt.md as `msgs[1]` (stable id `companion-honesty-rules`, Brick 5, never written to Jar 1)
5. `_retrieve(body)` — hybrid retrieval (see below); injects `Remember` as a **trailing system message** at `msgs[-1]` (stable id, never written to Jar 1)

All synthetic system lines (`PROFILE_ID`, `HONEST_ID`, `MEMORY_ID`) are skipped by the Jar-1 capture diff.

**`outlet(body)`** — captures assistant reply. No retrieval (model already answered).

**Failure handling:** each brick is in its own `try/except`. Failure is caught and swallowed — the chat always proceeds, the pipe always returns the body unchanged. Logs to `docker logs open-webui`.

**Context layout after inlet:**
```
msgs[0]   = profile system msg (Jar 3)              [companion-self-profile]
msgs[1]   = honesty/voice rules (Jar 3b)           [companion-honesty-rules]   ← Brick 5
msgs[2..n] = conversation (user/assistant turns)
msgs[n+1] = Remember system msg (retrieved memory, Jar 2 top hits)
```
Honesty sits right after the profile so it's in view before any content; retrieval is injected at the **bottom** so it's closest to the generation point.

### Housekeeping (`housekeeping.py`, long-running loop)
- Sleep-10-s loop.
- Idle check = latest `captured_at` older than 30 s.
- When idle with unindexed work: claim 20 rows (`indexed=0`), embed each with bge-small (CPU), send fixed instruction prompt to 27B requesting `SUMMARY:` / `KEYWORDS:` / `CONFIDENCE:` / `SALIENCE:`, parse, write an `index_entries` row, mark `indexed=1`, log to `events.log`.
- Never writes Jar 1 or `profile.md`.
- 27B calls are stdlib `urllib` only (no `requests` in the venv).
- Failure → batch stays unindexed and retries (max 5, then skip).
- **27B is slow under load and shared with the live chat.** While the model is busy serving the user, housekeeping's 27B calls time out (~180 s) and retry. This is normal.

---

## Environment & access

### Who I am
Base Bonsai 27B (ternary Qwen-3.8-27B) running via Open WebUI **12.3**. Chat: "Project Status Check". Host: `http://127.0.0.1:3000`. Model at `:8096`.

### The access trap (do not forget)
`run_command` runs inside the Open WebUI terminal sidecar — a near-empty chroot that does **not** see the companion folder. Do not try to reach the real host home from a plain `run_command`; it is empty. Use the containers below.

### Two working paths into the real files
- **Real companion folder → open-terminal**, path `/host`. `docker exec open-terminal bash -c '…'`. `/host` is the real host root (real `/proc`, `/sys`, `/dev`, and the real host home). The real writable companion folder is `/host/<host-path>/companion/`.
- **WebUI DB → open-webui.** `docker exec open-webui python3` on `/app/backend/data/webui.db` (as root). Function row in table `function` (singular); models in table `model`. Direct-DB writes are state-changing → confirm before updating.

### data/ is one shared host bind
Same `record.sqlite` from both containers. Reads/writes are identical.

### Port map (verified live)
| Port | Service | From sidecar | From open-webui |
|------|---------|-------------|-----------------|
| 3000 | Open WebUI (v12.3) | 200 | 200 (host network) |
| 8080 | OpenTerminal | 200 | 200 |
| 8096 | Bonsai 27B llama.cpp API | 200 | 200 |

`llama_cpp_api = http://127.0.0.1:8096` (from the REAL host where housekeeping runs). The 27B is a host process (llama-server, bound 0.0.0.0:8096), so 127.0.0.1 is correct there. An earlier build pointed housekeeping at the box's tailnet IP instead of loopback — that was the bug (every 27B call timed out until fixed 2026-10-21). No auth. The pipe does NOT call llama.cpp; only housekeeping does.
Model id = `~/llama.cpp/Ternary-Bonsai-2-27B-PTQ1_0.gguf` (26.9B params, n_ctx 65536, PTQ1_0 ternary).

Admin API key: in `config/companion.yaml` (do not commit it).

---

## Systemd

Neither container boots systemd as PID 1. The real desktop host runs systemd. Persistence is Option A — a real-host `systemctl --user` unit.

- Unit file: `~/.config/systemd/user/companion-housekeeping.service`
  - `Description=Companion housekeeping (Jar 2 index writer)`
  - `WorkingDirectory=$COMPL_HOME`
  - `ExecStart=$COMPL_HOME/.venv/bin/python3 $COMPL_HOME/housekeeping.py`
  - `Restart=on-failure; RestartSec=5`
  - `StandardOutput=append:$COMPL_HOME/logs/events.log`
  - `StandardError=append:$COMPL_HOME/logs/events.log`
  - `WantedBy=default.target`
- Enabled: `default.target.wants/companion-housekeeping.service` symlink present → starts with desktop login.
- **Note:** a `--user` unit lives inside your session — starts at login, stops when session ends. For boot-without-login: `loginctl enable-linger <your-username>` on the host.

---

## File paths (inventory)

| Path | State |
|------|-------|
| `$COMPL_HOME/data/record.sqlite` | EXISTS — Jar 1 (`messages`) + Jar 2 (`index_entries`) |
| `$COMPL_HOME/data/profile.md` | EXISTS — Jar 3 (550 B) |
| `$COMPL_HOME/data/companion_pipe.py` | EXISTS — profile-inject + **honesty-inject** + hybrid-retrieve + bottom-insertion version |
| `$COMPL_HOME/data/hfcache/` | EXISTS — persistent bge-small cache (dim 384) |
| `$COMPL_HOME/config/companion.yaml` | EXISTS — retrieval defaults, model_path, llama_cpp_api |
| `$COMPL_HOME/logs/events.log` | EXISTS — housekeeping log |
| `$COMPL_HOME/housekeeping.py` | EXISTS (built) |
| `$COMPL_HOME/.venv/` | EXISTS — sentence_transformers, numpy, pyyaml, torch (CPU); no requests |
| `$COMPL_HOME/config/prompt.md` | REMOVED (old planned location) — Brick 5 now lives at `data/prompt.md` (pipe container only sees `data/`) |
| `$COMPL_HOME/webhook_listener.py` | EXISTS (pre-existing, unrelated) |
| `~/.config/systemd/user/companion-housekeeping.service` | EXISTS — Option A; enabled, running |
| `$COMPL_HOME/data/prompt.md` | EXISTS — Brick 5 (honesty/voice rules, 1427 B), injected as `msgs[1]` |
| `$COMPL_HOME/data/export/`, `data/index/` | EXISTS (empty) |

---

## Current verified progress (live state, 2026-10-21)

- **Brick 1 (Jar 1 pipe)** — DONE & LIVE. Pipe in WebUI function row, `is_active=1`, `is_global=0`, `filterIds=["probe"]`. Fires on BonsaiTEST only. Symlink inside container fixes mount path.
- **Brick 2 (profile injection)** — DONE & LIVE. Profile loads into every BonsaiTEST session.
- **Brick 3 (housekeeping)** — DONE & LIVE (restored). Unit file recreated. bge loaded. Claiming 20 at a time. Retries valve working.
- **Brick 4 (search)** — DONE. Hybrid retrieval (keyword + bge cosine), recency-gated (7d default, 90d "think back" expand), salience-weighted. **Injected at bottom of context** (end of message list, after conversation). Never written to Jar 1.
- **Brick 5 (honesty, data/prompt.md)** — DONE & LIVE. Injected as `msgs[1]` (right after profile) via `_inject_honesty`; stable id `companion-honesty-rules`, never written to Jar 1. Pipe emits 3 stable system lines (`msgs[0]` profile, `msgs[1]` honesty, `msgs[-1]` Remember).
- **Brick 6 (voice)** — NOT STARTED.

### Retrieval injection position (changed 2026-10-21)
```python
# BEFORE (v1.16 doc):
msgs.insert(1, {  # index 1 — right after profile (top)
    "id": MEMORY_ID,
    "role": "system",
    "content": text,
    "children_ids": [],
})

# AFTER (v12.3, 2026-10-21):
msgs.append({  # end of list — after full conversation (bottom)
    "id": MEMORY_ID,
    "role": "system",
    "content": text,
    "children_ids": [],
})
```
Rationale: retrieval content is closest to the generation point. Better for prefill. Model weights recent tokens more heavily for instruction-following.

---

## Operational caveats
1. The 27B is slow under load and shared with the live chat. Housekeeping's 27B calls time out (~180 s) when the model is busy. Retries valve (max 5, then skip) prevents stalling.
2. The `messages` table has `captured_at` reliable but `timestamp` mostly NULL. Housekeeping's idle check keys on `captured_at`. Do not switch back to `timestamp`.
3. The venv has no `requests`. Keep housekeeping's 27B calls on stdlib `urllib`.
4. bge-small must stay at `companion/data/hfcache` (persistent). Do not fall back on the container's ephemeral HF cache.
5. `profile.md` lives at `data/profile.md`. `companion.yaml` must point there (earlier drift pointed it at `config/profile.md`).
6. The pipe code is stored in the WebUI DB `function` table (`content` column), NOT the file on disk. Edits to the file alone don't change the running pipe — update the DB row. The function-module cache is **content-keyed** (reads `content` fresh from the DB each request; only reuses the cached compiled module if it equals the DB content), so a direct `UPDATE content=...` invalidates the cache — no restart or `updated_at` bump needed.
7. The open-webui container's mount layout changed (2026-10-21). The companion folder is no longer bind-mounted inside the container at the same path the host sees. Fixed with a symlink to `/host/...`. If the container is rebuilt, re-apply.
8. `housekeeping.py` loads `companion.yaml` ONCE at `main()`; the loop never re-reads it. Changing `llama_cpp_api` (or any config) requires `systemctl --user restart companion-housekeeping.service`.
9. `housekeeping` runs on the REAL host via systemd --user. Use `127.0.0.1:8096` for its llama.cpp calls (host process). The tailnet IP is dead from the host.
10. `tail -f $COMPL_HOME/logs/events.log` is the authoritative live view of housekeeping health.