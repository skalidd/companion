# BLUEPRINT v3.1 — as-built corrections
**2026-10-23, after live verification.** Supersedes the "still unconfirmed"
section of BLUEPRINT-v3.md. Nothing here is theory; every claim below was read
off the running box.

---

## What I changed

**B1 fixed in code.** `housekeeping.py` line ~323, the terminal
`(skipped: model unavailable)` insert, now supplies `chat_id`. Compiles clean.
Replaced the old BUGFIX comment with the actual causal chain:
missing NOT NULL column → IntegrityError → whole batch transaction aborts →
retry counter never commits → pinned below `max_retry` → re-claims the same
20 rows every 10s forever.

**Service stopped, not restarted.** `systemctl --user stop
companion-housekeeping`. Rationale below. It is now `inactive` and will stay
that way until a summarizer is up.

---

## State of the DB right now

| Count | Meaning |
|---|---|
| 584 | `messages` (Jar 1) — verbatim, intact, still being captured |
| 528 | `index_entries` with `indexed=1` |
| 18 | `indexed=0`, **retries = 4** |
| 38 | messages with no `index_entries` row at all |
| 0 | rows marked skipped |

Jar 1 is fine. Only labels are missing. All 56 of those are re-indexable at will.

### Why I did not restart

Nothing is listening on 8096. `ss -ltnp` shows only :8000 and :8081.
:8081 is Strata/llama.cpp serving `qwen3.8-flash-next-iq3_s` (pid 78112).
The 27B is not running at all.

With B1 fixed, a running housekeeping against a dead endpoint does something
*worse* than the old crash loop: it now succeeds at incrementing retries.
The 18 stuck rows are at 4/5. One more cycle each takes them to 5/5 →
terminal `skipped`. A skipped row is a valid indexed row that will never be
retried, so those 18 would silently need a manual reset.

So: fix is in, service stays down, start it when a summarizer is up.
Do not let it run blind.

---

## D1 is already built — and has a defect

Blueprint v3 proposed adding a `model` column. It already exists, as
`messages.models`, and it is stamped on **584 of 584 rows**. `_model_short()`
(companion_pipe.py:92) reduces the WebUI model object to a name. The pipe
takes `__metadata__` in both `inlet` (433) and `outlet` (469) and reads
`md.get('model')`.

Distribution of stamped values:

| count | value |
|---|---|
| 296 | `Bonsai` |
| 165 | `BonsaiTEST` |
| 34 | `qwen3.8-flash-next-iq3_s` |
| 86 | full ~2 KB JSON **object**, name `Bonsai` |
| 1 | full JSON object, name `BonsaiTEST` |
| 1 | `~/llama.cpp/Ternary-Bonsai-2-27B-PTQ1_0.gguf` |

Two consequences:

1. **D2's model field can be fed straight from this column.** The stamped
   values are Open WebUI model ids — `Bonsai`, `BonsaiTEST`,
   `qwen3.8-flash-next-iq3_s` — which is exactly what
   `/api/v1/chat/completions` wants. D3 (legacy backfill) is unnecessary;
   there are no NULLs.

2. **87 rows store the whole object instead of the short name.** At the time
   this section was written I read that as proof the deployed pipe differs from
   `data/companion_pipe.py`. That inference was **wrong** — see the next
   section.

---

## CLOSED 2026-10-23 (later same day): which pipe is canonical

Located it. `docker` is podman on this box; the container is `open-webui`,
and its app DB is not a bind mount, it is a named volume:

```
open-webui -> $XDG_DATA_HOME/containers/storage/volumes/open-webui/_data
           -> /app/backend/data          (this is where the `function` table lives)
/ -> /host                                (rw bind)
$COMPL_HOME/data -> $COMPL_HOME/data     (same path, in-container)
```

That last bind is why the pipe finds `record.sqlite` from inside the container
without any path translation. Dumped the deployed function: exactly **one**
pipe is installed, `id='probe'`, `name='companion_pipe'`, 19160 chars,
`updated_at 1792603577` = 2026-10-21 12:26 CDT. Copy kept at
`data/_deployed_dump/companion_pipe.py` (19160 bytes) for diffing.

**The deployed copy does have `_model_short()`** — defined at line 72, called
at 192 when the capture insert is built, and again at 444/465 in the log lines.
It writes `json.dumps([mshort])`. So the 87 fat rows were never a stale-code
signal at all. They are **legacy**: every one is dated 2026-10-12 15:16:16 →
2026-10-13 07:33:26, all before the Oct 21 function update, and there are zero
fat rows after it. `messages` has no migration history; the column just got
filled differently early on.

Diff, deployed (19160) vs `data/companion_pipe.py` (20122): the local file is a
**superset**. It adds `_resolve_data_dir()`, which probes `COMPANION_DATA`,
`$COMPL_HOME/data`, `/host/...` etc. for `record.sqlite`. The
deployed copy has the one-liner
`DATA_DIR = os.environ.get("COMPANION_DATA", "$COMPL_HOME/data")`
(line 35). Both resolve correctly here because of the same-path bind.

**Verdict: `data/companion_pipe.py` is canonical.** Deploying = paste it into
Admin → Functions, function id `probe`. Not a file copy, not a restart. B5's
"three hand-mirrored copies" is down to two real ones plus this dump.

### Consequences for the fat rows — smaller than they looked

Of the 87, **81 already have an `indexed=1` row**; the other 6 have no
`index_entries` row at all, and none are sitting at `indexed=0`. So they will
not flow through D2 in the normal course. The reader fix is still worth doing
(one `json.loads` + isinstance in housekeeping) because it is cheap and makes
the column safe to read, but it is hygiene, not a blocker.

What actually matters for D2, counted over all 586 rows:

| count | value a tolerant reader resolves to |
|---|---|
| 382 | `Bonsai` |
| 166 | `BonsaiTEST` |
| 36 | `qwen3.8-flash-next-iq3_s` |
| 1 | `~/llama.cpp/Ternary-Bonsai-2-27B-PTQ1_0.gguf` |
| 1 | nothing — empty array |

Two rows out of 586 cannot be fed to `/api/v1/chat/completions` as a `model`.
So: tolerant reader, plus a guard that skips-and-defers an unresolvable model
rather than posting a garbage model name. That is the whole defect surface.

---

## Updated order

1. ~~Locate the deployed pipe source.~~ **Done** — `data/companion_pipe.py`
   is canonical, deployment is a paste into Functions id `probe`.
2. Make the reader tolerant: `json.loads`, then if the element is a dict take
   `name or id`; if a str use it as-is. Skip-and-defer when the resolved value
   is not a loadable Open WebUI model id. Two rows qualify today.
3. D2 transport: `llama_cpp_api: http://127.0.0.1:8096` →
   `open_webui_base` + `/api/v1/chat/completions` with the existing token.
   Per-message `model` from the column. Note yaml already carries
   `open_webui_base: http://127.0.0.1:3000` and a token verified 200.
4. B8 first among the cleanups — the token goes from incidental to
   load-bearing the moment D2 lands. File is `-rw-r--r--`.
5. D5 backoff, then B4/B5.

---

## Corrected bug table

| # | Bug | Status |
|---|---|---|
| B1 | line-323 insert missing `chat_id` | **fixed in code, untested, service stopped** |
| B2 | was "separate bug" | same as B1, confirmed — one fix covers both |
| B3 | 18 rows pinned at retries=4 | **new** — residue of B1; verify they advance to 5 and get skipped, or reset them, once a summarizer exists |
| D1 | model stamp | **already implemented**, 585/586 resolvable to a model id |
| D3 | legacy backfill | **unnecessary** — no NULL models |
| — | 87 rows with full model object | **closed** — legacy from Oct 12–13, pre-dates the current deployed function; 81 already indexed. Not stale code. |
| B9 | `messages.ts` NULL in 584/586 rows | **new** — dead column. Live timestamp is `captured_at`; retrieval already uses it correctly. Do not date-filter on `ts`. |
| B10 | pipe deployed by manual paste, not tracked | **new** — no automated path from the canonical file to the running function; drift is silent. Keep `data/_deployed_dump/` as the diff target. |
| B4 | yaml `profile:`/`prompt:` → `config/`, files in `data/` | open |
| B5 | retrieval config mirrored in 3 pipe copies | open |
| B6 | no `Environment=COMPL_HOME`, no unit deps | open — and the unit has `WantedBy` in `[Unit]` at line 4, which systemd logs as *Unknown key, ignoring* on every start |
| B7 | stale `__pycache__` | cosmetic |
| B8 | token plaintext, world-readable | open — promote above B4/B5 |

### B6 addendum
The unit file is genuinely malformed: `WantedBy=default.target` appears in
`[Unit]` as well as `[Install]`. The `[Unit]` one is ignored with a warning on
every boot. Harmless today, but it means anyone reading that file learns the
wrong thing about how it starts. Also confirmed:
`StandardOutput=append:$COMPL_HOME/logs/events.log` — logs are in
that file, **not** the journal. `journalctl` shows only systemd's own lines.
That's why a 15-minute journal query came back empty while the loop was
actively spinning.