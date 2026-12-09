#!/usr/bin/env bash
# Probe one model arm: ping_modelli.sh PROVIDER MODEL [EFFORT]
# Prints: provider|model|effort|outcome|seconds   (used by `regista inventory --ping`)
# Runs from an empty temporary folder; the prompt only asks the model to answer "OK".
set -u
f="${1:-}"; m="${2:-}"; e="${3:-}"
t0=$(date +%s)
work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
run_with_timeout() {
  if command -v timeout >/dev/null 2>&1; then timeout 180 "$@"
  elif command -v gtimeout >/dev/null 2>&1; then gtimeout 180 "$@"
  else "$@"; fi
}
prompt="Reply with the single word OK."
case "$f" in
  agy)   out=$(cd "$work" && run_with_timeout agy --model "$m" --dangerously-skip-permissions -p "$prompt" 2>&1) ;;
  codex) out=$(cd "$work" && run_with_timeout codex exec --skip-git-repo-check --ephemeral -s read-only -m "$m" -c "model_reasoning_effort=\"$e\"" "$prompt" 2>&1) ;;
  *)     echo "$f|$m|${e:--}|ERR: unsupported provider (agy, codex)|0s"; exit 2 ;;
esac
rc=$?
s=$(( $(date +%s) - t0 ))
if printf '%s\n' "$out" | tail -3 | grep -q "OK"; then es=ok
else es="ERR($rc): $(printf '%s\n' "$out" | tail -2 | tr '\n' ' ' | cut -c1-140)"; fi
echo "$f|$m|${e:--}|$es|${s}s"
