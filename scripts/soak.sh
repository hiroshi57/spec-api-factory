#!/usr/bin/env bash
# dev に出したあと、しばらく様子を見る（既定 10 分）。
# /healthz・/readyz が失敗したら止める。/metrics の 5xx の割合が SOAK_MAX_5XX_RATE（既定 1%）を超えても止める。
set -euo pipefail
URL="${URL:?}"; MIN="${SOAK_MINUTES:-10}"; MAX_RATE="${SOAK_MAX_5XX_RATE:-0.01}"
H=()
[ -n "${SMOKE_TOKEN:-}" ] && H=(-H "Authorization: Bearer $SMOKE_TOKEN")
rate() {
  curl -fsS "$URL/metrics" | python3 -c "
import sys,re
t=e=0
for l in sys.stdin:
    m=re.match(r'api_requests_total\{api=\"[^\"]*\",status=\"(\d+)\"\} ([0-9.e+]+)', l)
    if m:
        n=float(m.group(2)); t+=n; e+=n if m.group(1).startswith('5') else 0
print(e/t if t else 0)"
}
for i in $(seq 1 $((MIN * 2))); do
  curl -fsS "$URL/healthz" >/dev/null || { echo "healthz 失敗（${i}回目）"; exit 1; }
  curl -fsS "$URL/readyz" >/dev/null || { echo "readyz 失敗（${i}回目）"; exit 1; }
  r=$(rate || echo 0)
  python3 -c "import sys; sys.exit(0 if float('$r') <= $MAX_RATE else 1)" || { echo "5xx の割合 $r が上限 $MAX_RATE を超えた"; exit 1; }
  sleep 30
done
echo "dev で ${MIN} 分問題なし"
