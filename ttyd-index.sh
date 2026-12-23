#!/usr/bin/env bash
# Usage: ttyd-index.sh <ttyd-binary> <out.html>
# Writes ttyd's own page with static/ttyd-bridge.js inlined, for `ttyd -I <out.html>`.
# The page is version-specific, so it is rebuilt when ttyd or the bridge changes.
# Prints the output path on success; prints nothing (exit 0) if it can't build it,
# and the caller then starts ttyd with its stock page.
set -uo pipefail
cd "$(dirname "$0")"

TTYD_BIN="$1"
OUT="$2"
BRIDGE="static/ttyd-bridge.js"
[[ -x "$TTYD_BIN" && -f "$BRIDGE" ]] || exit 0

bridge_hash="$( (sha256sum "$BRIDGE" 2>/dev/null || shasum -a 256 "$BRIDGE") | cut -c1-16)"
stamp="$("$TTYD_BIN" --version 2>&1 | head -1) $bridge_hash"
if [[ -s "$OUT" && "$(cat "$OUT.stamp" 2>/dev/null)" == "$stamp" ]]; then
  echo "$OUT"
  exit 0
fi

port="$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')" || exit 0
"$TTYD_BIN" -i 127.0.0.1 -p "$port" true >/dev/null 2>&1 &
pid=$!
tmp="$(mktemp)"
ok=0
for _ in $(seq 1 30); do
  if curl -sf --max-time 2 "http://127.0.0.1:$port/" -o "$tmp"; then ok=1; break; fi
  sleep 0.1
done
kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null

if [[ "$ok" == 1 ]] && python3 - "$tmp" "$BRIDGE" "$OUT" <<'PY'
import sys
page, bridge, out = (open(sys.argv[1], encoding="utf-8").read(),
                     open(sys.argv[2], encoding="utf-8").read(), sys.argv[3])
i = page.rfind("</body>")
if i < 0 or "</script" in bridge.lower():
    sys.exit(1)
open(out, "w", encoding="utf-8").write(page[:i] + "<script>" + bridge + "</script>" + page[i:])
PY
then
  echo "$stamp" > "$OUT.stamp"
  echo "$OUT"
fi
rm -f "$tmp"
exit 0
