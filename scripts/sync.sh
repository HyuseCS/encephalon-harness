#!/usr/bin/env bash
# Headless vault sync. Run by encephalon-sync.timer (weekly) or by hand.
# Needs claude, git, jq, python3 and flock. Exit 75 means another run holds the lock.
set -u
VAULT="$(cd "$(dirname "$0")/.." && pwd)"
LOCK="$VAULT/scripts/.sync.lock"
LOG="$VAULT/scripts/sync.log"
cd "$VAULT" || exit 1

log() { echo "$(date -Is) $*" >> "$LOG"; }

exec 9>"$LOCK"
if ! flock -n 9; then
  log "skipped: lock held"
  exit 75
fi

# What the agent must never change: code that runs, and text that instructs agents.
DIRS=(scripts .tools .claude .agents .codex .gemini .opencode .clinerules harness systemd)
FILES=(AGENTS.md CLAUDE.md GEMINI.md)

ALLOW=(Read Glob Grep Edit Write Agent
  'Bash(python3 scripts/repo-diff.py *)' 'Bash(python3 scripts/build-index.py *)'
  'Bash(git status *)' 'Bash(git add *)' 'Bash(git commit *)')
# Edit(path) rules cover Write too. Write(path) rules match nothing.
DENY=('Edit(//**/.git)' 'Edit(//**/.git/**)'
  'Read(//**/.env)' 'Read(//**/.env.*)' 'Read(//**/.ssh/**)' 'Read(//**/*.pem)' 'Read(//**/*.key)'
  'Read(//**/*credentials*)' 'Read(//**/.config/gh/**)' 'Read(//**/.claude/projects/**/*.jsonl)'
  'Bash(gh *)' 'Bash(git push *)'
  'Bash(git commit *-F*)' 'Bash(git commit *--file*)' 'Bash(git commit *--amend*)')
for d in "${DIRS[@]}"; do DENY+=("Edit(/$d/**)"); done
for f in "${FILES[@]}"; do DENY+=("Edit($f)"); done

fingerprint() {
  find "${DIRS[@]}" "${FILES[@]}" .git/config .git/hooks -type f \
    ! -path scripts/sync.log ! -path scripts/.sync.lock -exec sha256sum {} + 2>/dev/null | sort -k2
}

OWN=(':(exclude)scripts/sync.log' ':(exclude)scripts/.sync.lock')
if [ -n "$(git status --porcelain -- . "${OWN[@]}")" ]; then
  if ! { git add -A && git reset -q -- scripts/sync.log scripts/.sync.lock &&
         git commit -q -m "pre-sync snapshot"; } >> "$LOG" 2>&1; then
    log "FAILED: could not commit the pre-sync snapshot"
    exit 1
  fi
fi
BEFORE_HEAD=$(git rev-parse HEAD) || { log "FAILED: the vault is not a git repo with a commit"; exit 1; }
BEFORE=$(fingerprint)

out=$(claude -p "/sync headless" \
  --permission-mode dontAsk \
  --tools "Read,Write,Edit,Glob,Grep,Bash,Agent" \
  --allowedTools "${ALLOW[@]}" \
  --disallowedTools "${DENY[@]}" \
  --settings '{"permissions":{"blockWritesOutsideWorkingDirectories":true}}' \
  --strict-mcp-config \
  --max-budget-usd "${SYNC_MAX_BUDGET_USD:-5}" \
  --output-format json 2>> "$LOG" < /dev/null)
code=$?
status=$code

result=$(jq -ce 'if type == "array" then .[-1] else . end | select(.type == "result")' <<< "$out" 2>/dev/null)
if [ -z "$result" ]; then
  printf '%s\n' "$out" >> "$LOG"
  [ "$status" -ne 0 ] || status=1
  metrics="subtype=unparsed"
else
  jq -r '.result // empty, (.permission_denials[]? | "denied: \(.tool_name) \(.tool_input | tostring | .[:200])")' \
    <<< "$result" >> "$LOG"
  metrics=$(jq -r '"subtype=\(.subtype) cost_usd=\(.total_cost_usd) turns=\(.num_turns) duration_ms=\(.duration_ms) denials=\(.permission_denials // [] | length)"' <<< "$result")
  if ! jq -e '.subtype == "success" and .is_error != true and (.permission_denials // [] | length) == 0' \
    <<< "$result" > /dev/null; then
    [ "$status" -ne 0 ] || status=1
  fi
fi

changed=$(diff <(echo "$BEFORE") <(fingerprint) | sed -n 's/^[<>] [0-9a-f]*  //p'
  git diff --name-only "$BEFORE_HEAD" HEAD -- "${DIRS[@]}" "${FILES[@]}" "${OWN[@]}")
if [ -n "$changed" ]; then
  log "FAILED: protected files changed since $BEFORE_HEAD: $(sort -u <<< "$changed" | paste -sd ' ')"
  [ "$status" -ne 0 ] || status=1
fi

log "exit=$status $metrics"
exit "$status"
