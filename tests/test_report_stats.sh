#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
EXTRACT="$SCRIPT_DIR/../core/extract_report_stats.sh"

TMP_ROOT="$(mktemp -d)"
trap 'rm -rf "$TMP_ROOT"' EXIT

assert_eq() {
  local label="$1"
  local expected="$2"
  local actual="$3"
  if [[ "$actual" != "$expected" ]]; then
    echo "FAIL [$label]" >&2
    echo "  expected: $expected" >&2
    echo "  actual:   $actual" >&2
    exit 1
  fi
}

extract_snapshot() {
  local log_content="$1"
  local rd="$2"
  local en_g="${3:-true}"
  local en_t="${4:-true}"
  printf '%s\n' "$log_content" | awk -v rd="$rd" -v en_g="$en_g" -v en_t="$en_t" '
    $5 == "[SCORE]" && substr($0, 2, 10) == rd {
      m = $6
      gsub(/[][[:space:]]/, "", m)
      if (m ~ /^Google[46]?$/ && en_g == "true") line = $0
      else if (m ~ /^Trust[46]?$/ && en_t == "true") line = $0
    }
    END { print line }'
}

# ==========================================================
# Case 1: 上游 PR #116 原用例（经典无后缀标签、噪声行、未完轮次、UTC 边界、4 类结果、[Trust  ] 含空格）
# ==========================================================
mkdir -p "$TMP_ROOT/logs"
cat > "$TMP_ROOT/logs/pr116.log" <<'LOG'
[2026-10-13 20:00:00 UTC] [v4.3.5] [START] [Google] [US] yesterday-start
[2026-10-13 20:05:00 UTC] [v4.3.5] [SCORE] [Google] [US] 自检结论: ✅ yesterday
[2026-10-14 13:00:00 UTC] [v4.3.5] [INFO ] [Updater] [US] ✅ UA pool updated
[2026-10-14 13:00:01 UTC] [v4.3.5] [WARN ] [Updater] [US] ❌ keyword update failed
[2026-10-14 13:30:00 UTC] [v4.3.5] [SCORE] [Google] [US] 自检结论: ❌ 严重高危
[2026-10-14 14:00:00 UTC] [v4.3.5] [START] [Google] [US] start one
[2026-10-14 14:00:01 UTC] [v4.3.5] [WARN ] [Google] [US] action warning ⚠️
[2026-10-14 14:15:00 UTC] [v4.3.5] [SCORE] [Google] [US] 自检结论: ✅ | Prem: US | Music: US
[2026-10-14 15:00:00 UTC] [v4.3.5] [START] [Google] [US] start two
[2026-10-14 15:10:00 UTC] [v4.3.5] [SCORE] [Google] [US] 自检结论: ⚠️ 区域漂移
[2026-10-14 15:30:00 UTC] [v4.3.5] [START] [Google] [US] start probe failure
[2026-10-14 15:35:00 UTC] [v4.3.5] [SCORE] [Google] [US] 自检结论: 🚨 探针失效
[2026-10-14 16:00:00 UTC] [v4.3.5] [START] [Trust  ] [US] start three
[2026-10-14 16:05:00 UTC] [v4.3.5] [SCORE] [Trust  ] [US] 自检结论: ✅ 信用净化完成 (已成功注入 5 条无害流量)
[2026-10-14 17:00:00 UTC] [v4.3.5] [START] [Trust  ] [US] still running
[2026-10-15 00:00:00 UTC] [v4.3.5] [START] [Google] [US] tomorrow-start
[2026-10-15 00:05:00 UTC] [v4.3.5] [SCORE] [Google] [US] 自检结论: ✅ tomorrow
LOG

LOG_PR116="$(cat "$TMP_ROOT/logs/pr116.log")"
read -r G_TOTAL G_ENDED G_SUCCESS G_FAILED G_WARN G_ABORT T_TOTAL T_ENDED T_SUCCESS T_FAILED \
  < <(printf '%s\n' "$LOG_PR116" | "$EXTRACT" "2026-10-14")

g_rate="0.0"; t_rate="0.0"
[ "$G_ENDED" -gt 0 ] && g_rate=$(awk "BEGIN {printf \"%.1f\", ($G_SUCCESS/$G_ENDED)*100}")
[ "$T_ENDED" -gt 0 ] && t_rate=$(awk "BEGIN {printf \"%.1f\", ($T_SUCCESS/$T_ENDED)*100}")
actual_pr116="${G_TOTAL}:${G_ENDED}:${G_SUCCESS}:${G_FAILED}:${G_WARN}:${G_ABORT}:${g_rate}:${T_TOTAL}:${T_ENDED}:${T_SUCCESS}:${T_FAILED}:${t_rate}"
assert_eq "PR116 baseline" "3:4:1:1:1:1:25.0:2:1:1:0:100.0" "$actual_pr116"

snap_pr116="$(extract_snapshot "$LOG_PR116" "2026-10-14")"
[[ "$snap_pr116" == *"自检结论: ✅ 信用净化完成"* ]] || { echo "FAIL [PR116 snapshot]"; exit 1; }
snap_pr116_mod="$(printf '%s\n' "$snap_pr116" | awk '{m=$6; gsub(/[][[:space:]]/, "", m); print m}')"
snap_pr116_score="$(printf '%s\n' "$snap_pr116" | sed -E 's/^.*自检结论:[[:space:]]*//')"
assert_eq "PR116 snapshot mod" "Trust" "$snap_pr116_mod"
assert_eq "PR116 snapshot score" "✅ 信用净化完成 (已成功注入 5 条无害流量)" "$snap_pr116_score"

# ==========================================================
# Case 2: Fork 单栈 IPv4 日志（[Google4] / [Trust4 ]）
# ==========================================================
cat > "$TMP_ROOT/logs/single_v4.log" <<'LOG'
[2026-11-01 01:00:00 UTC] [v4.3.2-hardened.7] [START] [Google4] [US] start v4-1
[2026-11-01 01:01:00 UTC] [v4.3.2-hardened.7] [INFO ] [Google4] [US] ✅ non-score emoji must be ignored
[2026-11-01 01:05:00 UTC] [v4.3.2-hardened.7] [SCORE] [Google4] [US] 自检结论: ✅ | Prem: US | Music: US
[2026-11-01 02:00:00 UTC] [v4.3.2-hardened.7] [START] [Google4] [US] start v4-2 unfinished
[2026-11-01 03:00:00 UTC] [v4.3.2-hardened.7] [START] [Trust4 ] [US] start trust-v4
[2026-11-01 03:01:00 UTC] [v4.3.2-hardened.7] [WARN ] [Trust4 ] [US] ❌ non-score warning ignored
[2026-11-01 03:05:00 UTC] [v4.3.2-hardened.7] [SCORE] [Trust4 ] [US] 自检结论: ✅ 信用净化完成 (已成功注入 4 条无害流量)
LOG

LOG_V4="$(cat "$TMP_ROOT/logs/single_v4.log")"
assert_eq "Fork single-stack v4 total" "2 1 1 0 0 0 1 1 1 0" "$(printf '%s\n' "$LOG_V4" | "$EXTRACT" "2026-11-01")"
assert_eq "Fork single-stack v4 fam=4" "2 1 1 0 0 0 1 1 1 0" "$(printf '%s\n' "$LOG_V4" | "$EXTRACT" "2026-11-01" "4")"
assert_eq "Fork single-stack v4 fam=6" "0 0 0 0 0 0 0 0 0 0" "$(printf '%s\n' "$LOG_V4" | "$EXTRACT" "2026-11-01" "6")"

snap_v4="$(extract_snapshot "$LOG_V4" "2026-11-01")"
snap_v4_mod="$(printf '%s\n' "$snap_v4" | awk '{m=$6; gsub(/[][[:space:]]/, "", m); print m}')"
snap_v4_score="$(printf '%s\n' "$snap_v4" | sed -E 's/^.*自检结论:[[:space:]]*//')"
assert_eq "Fork v4 snapshot mod" "Trust4" "$snap_v4_mod"
assert_eq "Fork v4 snapshot score" "✅ 信用净化完成 (已成功注入 4 条无害流量)" "$snap_v4_score"

# ==========================================================
# Case 3: Fork 单栈 IPv6 日志（[Google6] / [Trust6 ]）
# ==========================================================
cat > "$TMP_ROOT/logs/single_v6.log" <<'LOG'
[2026-11-02 04:00:00 UTC] [v4.3.2-hardened.7] [START] [Google6] [JP] start v6-1
[2026-11-02 04:05:00 UTC] [v4.3.2-hardened.7] [SCORE] [Google6] [JP] 自检结论: ⚠️ 区域漂移 (Prem: US)
[2026-11-02 05:00:00 UTC] [v4.3.2-hardened.7] [START] [Trust6 ] [JP] start trust-v6
[2026-11-02 05:05:00 UTC] [v4.3.2-hardened.7] [SCORE] [Trust6 ] [JP] 自检结论: ❌ 净化受阻 (部分站点拦截或网络超时)
LOG

LOG_V6="$(cat "$TMP_ROOT/logs/single_v6.log")"
assert_eq "Fork single-stack v6 total" "1 1 0 0 1 0 1 1 0 1" "$(printf '%s\n' "$LOG_V6" | "$EXTRACT" "2026-11-02")"
assert_eq "Fork single-stack v6 fam=6" "1 1 0 0 1 0 1 1 0 1" "$(printf '%s\n' "$LOG_V6" | "$EXTRACT" "2026-11-02" "6")"
assert_eq "Fork single-stack v6 fam=4" "0 0 0 0 0 0 0 0 0 0" "$(printf '%s\n' "$LOG_V6" | "$EXTRACT" "2026-11-02" "4")"

# 禁用 Trust 时，快照应回退到当天最后一条 Google6 SCORE
snap_v6_only_g="$(extract_snapshot "$LOG_V6" "2026-11-02" "true" "false")"
snap_v6_mod="$(printf '%s\n' "$snap_v6_only_g" | awk '{m=$6; gsub(/[][[:space:]]/, "", m); print m}')"
assert_eq "Fork v6 disabled-trust snapshot mod" "Google6" "$snap_v6_mod"

# ==========================================================
# Case 4: Fork 双栈混跑日志（Google4/Google6/Trust4/Trust6 + 非结果行噪声）
# ==========================================================
cat > "$TMP_ROOT/logs/dual.log" <<'LOG'
[2026-11-03 00:01:00 UTC] [v4.3.2-hardened.7] [START] [Google4] [US] g4-1
[2026-11-03 00:05:00 UTC] [v4.3.2-hardened.7] [SCORE] [Google4] [US] 自检结论: ✅ | Prem: US
[2026-11-03 01:01:00 UTC] [v4.3.2-hardened.7] [START] [Google6] [US] g6-1
[2026-11-03 01:02:00 UTC] [v4.3.2-hardened.7] [WARN ] [Google6] [US] ⚠️ transient retry
[2026-11-03 01:05:00 UTC] [v4.3.2-hardened.7] [SCORE] [Google6] [US] 自检结论: ❌ 严重高危 (送中)
[2026-11-03 02:01:00 UTC] [v4.3.2-hardened.7] [START] [Google4] [US] g4-2
[2026-11-03 02:05:00 UTC] [v4.3.2-hardened.7] [SCORE] [Google4] [US] 自检结论: 🚨 探针失效
[2026-11-03 03:01:00 UTC] [v4.3.2-hardened.7] [START] [Google6] [US] g6-2
[2026-11-03 03:05:00 UTC] [v4.3.2-hardened.7] [SCORE] [Google6] [US] 自检结论: ✅ | Prem: US
[2026-11-03 04:00:00 UTC] [v4.3.2-hardened.7] [START] [Trust4 ] [US] t4-1
[2026-11-03 04:05:00 UTC] [v4.3.2-hardened.7] [SCORE] [Trust4 ] [US] 自检结论: ✅ 信用净化完成 (已成功注入 5 条无害流量)
[2026-11-03 05:00:00 UTC] [v4.3.2-hardened.7] [START] [Trust6 ] [US] t6-1
[2026-11-03 05:05:00 UTC] [v4.3.2-hardened.7] [SCORE] [Trust6 ] [US] 自检结论: ❌ 净化受阻 (部分站点拦截或网络超时)
[2026-11-03 06:00:00 UTC] [v4.3.2-hardened.7] [SCORE] [Google7] [US] 自检结论: ✅ invalid-family-ignored
LOG

LOG_DUAL="$(cat "$TMP_ROOT/logs/dual.log")"
assert_eq "Dual-stack total" "4 4 2 1 0 1 2 2 1 1" "$(printf '%s\n' "$LOG_DUAL" | "$EXTRACT" "2026-11-03")"
assert_eq "Dual-stack fam=4" "2 2 1 0 0 1 1 1 1 0" "$(printf '%s\n' "$LOG_DUAL" | "$EXTRACT" "2026-11-03" "4")"
assert_eq "Dual-stack fam=6" "2 2 1 1 0 0 1 1 0 1" "$(printf '%s\n' "$LOG_DUAL" | "$EXTRACT" "2026-11-03" "6")"

# ==========================================================
# Case 5: 非法参数拦截（日期与地址族均返回退出码 2）
# ==========================================================
set +e
printf '' | "$EXTRACT" "bad-date" >/dev/null 2>&1
rc_bad_date=$?
printf '' | "$EXTRACT" "2026-11-03" "5" >/dev/null 2>&1
rc_bad_fam=$?
set -e
assert_eq "Invalid date exit code" "2" "$rc_bad_date"
assert_eq "Invalid family exit code" "2" "$rc_bad_fam"

echo "report stats regression passed: PR116=$actual_pr116 + single_v4 + single_v6 + dual + invalid_args"
