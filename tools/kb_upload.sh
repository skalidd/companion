#!/usr/bin/env bash
# kb_upload.sh — upload a research doc into the OWU "research" KB and attach it.
# Usage: kb_upload.sh FILEPATH
# Prints "<file_id> <kb_id>" on success; exits nonzero on any failure.
# Chain verified 2026-11-14: create file (async, poll to completed) -> file/add.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
CFG="${COMPL_HOME:-$HOME}/companion/config/companion.yaml"
BASE=$(sed -n 's/^open_webui_base:[[:space:]]*"\{0,1\}\([^"]*\)".*/\1/p' "$CFG")
KEY=$(sed -n 's/^open_webui_token:[[:space:]]*"\{0,1\}\([^"]*\)".*/\1/p' "$CFG")
KBID=$(sed -n 's/^research_kb_id:[[:space:]]*"\{0,1\}\([^"]*\)".*/\1/p' "$CFG")
B="$BASE/api/v1"

FILE="${1:?usage: kb_upload.sh FILEPATH}"
[ -f "$FILE" ] || { echo "kb_upload: no such file: $FILE" >&2; exit 1; }
[ -n "$BASE" ] && [ -n "$KEY" ] && [ -n "$KBID" ] || { echo "kb_upload: missing base/token/research_kb_id in $CFG" >&2; exit 1; }

F=$(curl -s -m 60 -X POST -H "Authorization: Bearer $KEY" \
    -F "file=@${FILE};type=text/markdown" "$B/files/")
FID=$(echo "$F" | python3 -c 'import json,sys;print(json.load(sys.stdin).get("id",""))')
[ -n "$FID" ] || { echo "kb_upload: upload failed: $F" >&2; exit 1; }

# File processing is async: poll until data.status is completed (or give up).
for i in $(seq 1 18); do
  ST=$(curl -s -m 15 -H "Authorization: Bearer $KEY" "$B/files/$FID" \
       | python3 -c 'import json,sys;print((json.load(sys.stdin).get("data") or {}).get("status",""))' 2>/dev/null || true)
  case "$ST" in
    completed|processed) break ;;
    failed|error) echo "kb_upload: file processing failed ($FID)" >&2; exit 1 ;;
  esac
  sleep 5
done
if [ "${ST:-}" != "completed" ] && [ "${ST:-}" != "processed" ]; then
  echo "kb_upload: timeout waiting for processing (last=$ST) file_id=$FID" >&2
  exit 1
fi

A=$(curl -s -m 90 -X POST -H "Authorization: Bearer $KEY" \
    -H 'Content-Type: application/json' -d "{\"file_id\":\"$FID\"}" \
    "$B/knowledge/$KBID/file/add")
echo "$A" | grep -q "\"id\"" || { echo "kb_upload: file/add failed: $A" >&2; exit 1; }

echo "$FID $KBID"
