#!/usr/bin/env bash
# Post-build verification gate (plan §9). Exit non-zero on any failure.
#
#   scripts/verify.sh                 lint + types + every tier except hil
#   scripts/verify.sh --quick         lint + types + smoke + unit
#   scripts/verify.sh --tier T ...    only the given tier(s) (repeatable)
#   scripts/verify.sh --only EXPR     pytest -k EXPR (combinable with --tier/--quick)
#   scripts/verify.sh --no-lint       skip ruff/mypy (fast inner loop)
set -euo pipefail

cd "$(dirname "$0")/.."

ALL_TIERS=(smoke unit integration system security stress torture perf)
tiers=()
only=""
lint=1

usage() { sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --quick) tiers+=(smoke unit); shift ;;
    --tier) [[ $# -ge 2 ]] || { usage; exit 2; }; tiers+=("$2"); shift 2 ;;
    --only) [[ $# -ge 2 ]] || { usage; exit 2; }; only="$2"; shift 2 ;;
    --no-lint) lint=0; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "verify.sh: unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

# ${arr[@]+...}: an empty array is an unbound variable under `set -u` on bash 3.2 (macOS).
for t in ${tiers[@]+"${tiers[@]}"}; do
  [[ "$t" == hil ]] && { echo "verify.sh: hil runs manually (checklists/hil.md), not here" >&2; exit 2; }
  [[ " ${ALL_TIERS[*]} " == *" $t "* ]] || { echo "verify.sh: unknown tier: $t" >&2; exit 2; }
done
[[ ${#tiers[@]} -eq 0 ]] && tiers=("${ALL_TIERS[@]}")

run() { echo "==> $*"; "$@"; }
UV=(uv run --locked)

if [[ $lint -eq 1 ]]; then
  run "${UV[@]}" ruff check .
  run "${UV[@]}" ruff format --check .
  run "${UV[@]}" mypy
fi

marker=$(printf ' or %s' "${tiers[@]}"); marker="(${marker:4}) and not hil"
args=(-m "$marker")
[[ -n "$only" ]] && args+=(-k "$only")

set +e
"${UV[@]}" pytest "${args[@]}"
rc=$?
set -e
# 5 = no tests collected: fine for a tier/filter with nothing in it yet.
if [[ $rc -eq 5 ]]; then echo "verify.sh: no tests matched ($marker${only:+, -k $only})"; rc=0; fi
[[ $rc -ne 0 ]] && { echo "verify.sh: FAILED (pytest exit $rc)" >&2; exit "$rc"; }

run "${UV[@]}" python scripts/matrix_coverage.py
echo "verify.sh: OK"
