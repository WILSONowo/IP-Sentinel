#!/usr/bin/env bash
# Extract report statistics from normalized sentinel log text on stdin.
# Usage: extract_report_stats.sh [YYYY-MM-DD] [4|6]
# - When a UTC date is supplied (non-empty), records outside that UTC day are ignored.
# - When a family (4 or 6) is supplied, only matching dual/single-stack modules
#   (Google4/Trust4 or Google6/Trust6) are counted; otherwise Google/Google4/Google6
#   and Trust/Trust4/Trust6 are aggregated together.
# Output: google_total google_ended google_success google_failed google_warn google_abort \
#         trust_total trust_ended trust_success trust_failed
set -euo pipefail

UTC_DATE="${1:-}"
FAMILY="${2:-}"
if [[ -n "$UTC_DATE" && ! "$UTC_DATE" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]]; then
    echo "invalid report date: $UTC_DATE" >&2
    exit 2
fi
if [[ -n "$FAMILY" && "$FAMILY" != "4" && "$FAMILY" != "6" ]]; then
    echo "invalid address family: $FAMILY" >&2
    exit 2
fi

awk -v utc_date="$UTC_DATE" -v family="$FAMILY" '
    {
        # BWK/mawk safe prefix check on the bracketed UTC date token.
        if (utc_date != "" && \
            (length($1) != length(utc_date) + 1 || \
             substr($1, 1, 1) != "[" || \
             substr($1, 2, length(utc_date)) != utc_date)) next
    }
    function canonical(value) {
        gsub(/[][[:space:]]/, "", value)
        return value
    }
    $5 == "[START]" || $5 == "[SCORE]" {
        module = canonical($6)
        if (module !~ /^(Google|Trust)[46]?$/) next
        mod_fam = ""
        if (module ~ /[46]$/) {
            mod_fam = substr(module, length(module), 1)
            base = substr(module, 1, length(module) - 1)
        } else {
            base = module
        }
        if (family != "" && mod_fam != family) next

        if ($5 == "[START]") {
            total[base]++
        } else {
            # A SCORE event is the authoritative end-of-round marker. Counting it
            # directly avoids matching start/score timestamps and incomplete rounds.
            ended[base]++
            if (index($0, "✅")) success[base]++
            if (index($0, "❌")) failed[base]++
            if (index($0, "⚠️")) warned[base]++
            if (index($0, "🚨")) aborted[base]++
        }
    }
    END {
        print total["Google"] + 0, ended["Google"] + 0, \
              success["Google"] + 0, failed["Google"] + 0, \
              warned["Google"] + 0, aborted["Google"] + 0, \
              total["Trust"] + 0, ended["Trust"] + 0, \
              success["Trust"] + 0, failed["Trust"] + 0
    }
'
