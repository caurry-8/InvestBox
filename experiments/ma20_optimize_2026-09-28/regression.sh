#!/usr/bin/env bash
# MA20 优化后的端到端回归（走 API:4000，含 5s 超时）
# 只读：只发筛选请求，不改任何数据。

API=http://localhost:4000

run_case() {
  local name="$1"
  local body="$2"
  local out code json timing
  out=$(curl --noproxy '*' -s -o /tmp/_sr.json -w "%{http_code} %{time_total}" \
    -X POST "$API/screening/run" -H "content-type: application/json" -d "$body" 2>/dev/null)
  code=$(printf '%s' "$out" | cut -d' ' -f1)
  timing=$(printf '%s' "$out" | cut -d' ' -f2)
  json=$(cat /tmp/_sr.json)
  printf '%-34s HTTP %-4s %7.3fs  ' "$name" "$code" "$timing"
  printf '%s' "$json" | python -c "
import sys, json
raw = sys.stdin.read().strip()
try:
    d = json.loads(raw)
except Exception:
    print('(非 JSON)', raw[:120]); raise SystemExit
if 'error' in d:
    print('ERROR', d.get('error'), str(d.get('message',''))[:80])
else:
    print('size=%-5s eval=%-5s skip=%-4s unavail=%-4s matched=%s' % (
        d.get('universe_size'), d.get('evaluated_count'),
        d.get('skipped_count'), d.get('data_unavailable_count'), d.get('matched_count')))
" 2>&1
}

echo "===== 本轮修复目标 ====="
run_case "MA20 > 10" '{"universe":"a_share","logic":"and","conditions":[{"field":"ma20","operator":">","value":10}]}'
run_case "MA20 > 10 (第2次)" '{"universe":"a_share","logic":"and","conditions":[{"field":"ma20","operator":">","value":10}]}'
run_case "MA20 > 10 (第3次)" '{"universe":"a_share","logic":"and","conditions":[{"field":"ma20","operator":">","value":10}]}'

echo ""
echo "===== 回归（必须与修复前一致）====="
run_case "change_pct > 3" '{"universe":"a_share","logic":"and","conditions":[{"field":"change_pct","operator":">","value":3}]}'
run_case "turnover_rate > 5" '{"universe":"a_share","logic":"and","conditions":[{"field":"turnover_rate","operator":">","value":5}]}'
run_case "volume_ratio > 2" '{"universe":"a_share","logic":"and","conditions":[{"field":"volume_ratio","operator":">","value":2}]}'
run_case "change_pct>3 AND turnover_rate>5" '{"universe":"a_share","logic":"and","conditions":[{"field":"change_pct","operator":">","value":3},{"field":"turnover_rate","operator":">","value":5}]}'

echo ""
echo "===== 技术路其他条件 ====="
run_case "MA60 > 10" '{"universe":"a_share","logic":"and","conditions":[{"field":"ma60","operator":">","value":10}]}'
run_case "MA20 > MA60" '{"universe":"a_share","logic":"and","conditions":[{"field":"ma20","operator":">","value":{"field_ref":"ma60"}}]}'
run_case "RSI > 50" '{"universe":"a_share","logic":"and","conditions":[{"field":"rsi","operator":">","value":50}]}'
