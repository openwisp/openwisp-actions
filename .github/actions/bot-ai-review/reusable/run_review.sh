#!/usr/bin/env bash
# Run the selected AI review and extract its findings.
set -euo pipefail

DIR=$(dirname "$(realpath "$0")")
if [ -z "$MODEL" ]; then
  echo "::error::Set OPENCODE_PROVIDER and the AI_REVIEW*_MODEL variable for $STAGE"
  exit 1
fi
EVENTS="$RUNNER_TEMP/events.jsonl"
OUTPUT="$RUNNER_TEMP/output.txt"
export XDG_DATA_HOME="${RUNNER_TEMP:?}/opencode-data"
export XDG_CONFIG_HOME="$XDG_DATA_HOME/config"
export XDG_CACHE_HOME="$XDG_DATA_HOME/cache"
export XDG_STATE_HOME="$XDG_DATA_HOME/state"
# Stop the memory-limited review before deleting its credential database.
REVIEW=""
cleanup() {
  if [ -n "$REVIEW" ]; then
    kill -TERM "$REVIEW" 2>/dev/null || true
    wait "$REVIEW" 2>/dev/null || true
  fi
  rm -rf -- "$XDG_DATA_HOME"
}
trap cleanup EXIT
install -d -m 700 "$XDG_DATA_HOME" "$XDG_CONFIG_HOME/opencode"
CONFIG="$XDG_CONFIG_HOME/opencode/opencode.json"
# Retained output lives outside the review tree. Allow only those directories,
# not the adjacent credential database, and keep the output read-only.
jq --arg env_files "${ALLOW_ENV_FILES:-false}" \
  --arg tool_output "$XDG_DATA_HOME/opencode/tool-output/*" \
  --arg shell_output "$XDG_DATA_HOME/opencode/shell/*" '
  if $env_files == "true" then
    (.permissions[] | select(.action == "read" and
      (.resource == "*.env" or .resource == "*.env.*"))).effect = "allow"
  else . end |
  .permissions += [
    {action: "external_directory", resource: $tool_output, effect: "allow"},
    {action: "edit", resource: $tool_output, effect: "deny"},
    {action: "external_directory", resource: $shell_output, effect: "allow"},
    {action: "edit", resource: $shell_output, effect: "deny"}
  ]' "$DIR/../opencode.json" >"$CONFIG"

# OpenCode v2 uses the current directory for both API queries and the review session.
cd "$PR_DIR"
AUTH="$XDG_DATA_HOME/credentials.json"
TOKENS=""
if [[ "$MODEL" == github-copilot/* ]] || [ -f "$AUTH" ]; then
  # Copilot uses the original device token throughout a review. Keep it off command lines.
  if ! TOKENS=$(jq -er --arg provider "${MODEL%%/*}" '
      .[] | select(.integrationID == $provider) | .value |
      (.refresh, .access, .key) | select(type == "string" and test("\\S"))
    ' "$AUTH" 2>/dev/null); then
    echo "::error::Could not check model output for credentials"
    exit 1
  fi
  if ! opencode auth import --standalone <"$AUTH" >/dev/null 2>&1; then
    echo "::error::Could not import OpenCode credentials"
    exit 1
  fi
  rm -f "$AUTH"
fi

timeout --kill-after=5s 60s python3 -I "$DIR/validate_opencode.py" "$CONFIG" "$MODEL" "${EFFORT:-}"
if [ -n "${EFFORT:-}" ]; then
  MODEL="$MODEL#$EFFORT"
fi
chmod a-w "$DATA_DIR"/*
INPUTS=("$DATA_DIR/pr.diff")
if { [ "$STAGE" = review ] || [ "$STAGE" = final-review ]; } && [ -s "$DATA_DIR/guidance.md" ]; then
  INPUTS+=("$DATA_DIR/guidance.md")
fi
if [ "$STAGE" = review ]; then
  INPUTS+=("$DATA_DIR/threat-model.rst")
fi
INPUTS+=("$DATA_DIR/context.json" "$DATA_DIR/history.json")
if [ -s "$DATA_DIR/ci-results.json" ]; then
  INPUTS+=("$DATA_DIR/ci-results.json")
fi
REVIEW_MINUTES=50
PROMPT=$("$DIR/build_prompt.sh" "$STAGE" "$REVIEW_MINUTES" \
  "$RUNNER_TEMP/shared-guidance/guidance.md")
# Text attachments are inlined into the initial model request. Passing paths
# avoids exceeding the model context before the reviewer can page through them.
PROMPT+=$'\n'"Read each review input from its path:"
for input in "${INPUTS[@]}"; do
  PROMPT+=$'\n'"$input"
  # OpenCode's read tool truncates very long lines. Use the isolated system
  # interpreter so the PR cannot alter the bytes returned by its virtualenv.
  if [ "$(wc -c <"$input")" -gt 51200 ]; then
    printf -v READ_COMMAND "/usr/bin/python3 -I -S -c '%s' %q OFFSET" \
      'import sys; f = open(sys.argv[1], "rb"); f.seek(int(sys.argv[2])); print(repr(f.read(4096)))' \
      "$input"
    PROMPT+=$'\n'"If a line is truncated, use the command below with a byte OFFSET."
    PROMPT+=$'\n'"It returns up to 4096 bytes as a Python bytes literal; increase OFFSET to continue."
    PROMPT+=$'\n'"$READ_COMMAND"
  fi
done
export AI_REVIEW_STARTS="$RUNNER_TEMP/tool-starts.jsonl"
STATUS=0
: >"$EVENTS"
: >"$AI_REVIEW_STARTS"
OOM_FILE="$RUNNER_TEMP/review-oom"
rm -f "$OOM_FILE"
# Leave room for the workflow and any CI services that are already running.
MEMORY_LIMIT=$(awk '/^MemAvailable:/ { printf "%.0f\n", $2 * 1024 * 3 / 4 }' /proc/meminfo)
bash "$DIR/limit_memory_usage.sh" "$MEMORY_LIMIT" "$OOM_FILE" \
  timeout --verbose --kill-after=30s "${REVIEW_MINUTES}m" opencode run --standalone --format json \
  --model "$MODEL" -- "$PROMPT" </dev/null >"$EVENTS" &
REVIEW=$!
# On cancellation, stop the review via the EXIT trap. Exit 130 for SIGINT
# (interrupt) and 143 for SIGTERM (termination).
trap 'exit 130' INT
trap 'exit 143' TERM
# Print tool calls and resource usage while the review runs: if the runner is lost,
# the events are lost with it. Disable workflow commands while printing model output.
STOP=$(openssl rand -hex 16)
echo "::stop-commands::$STOP"
python3 "$DIR/print_progress.py" "$REVIEW" "$AI_REVIEW_STARTS" "$EVENTS" <<<"$TOKENS" &
PROGRESS=$!
bash "$DIR/monitor_resources.sh" "$REVIEW" 60 &
MONITOR=$!
wait "$REVIEW" || STATUS=$?
REVIEW=""
trap - INT TERM
wait "$PROGRESS" "$MONITOR" || true
echo "::$STOP::"
if [ -f "$OOM_FILE" ]; then
  echo "memory_limit_exceeded=true" >>"$GITHUB_OUTPUT"
  echo "::error::AI review exceeded its memory limit. Request another review."
  exit 1
fi
if [ "$STATUS" -eq 124 ]; then
  echo "::warning::The review hit the $REVIEW_MINUTES-minute limit"
fi

# Pass tokens through stdin so sandbox processes cannot read them in the process list.
# Drop empty lines, which would match any output.
check_credentials() {
  if printf '%s\n' "$TOKENS" | sed '/^$/d' | grep -qF -f - "$1"; then
    echo "::error::The model output contains a credential"
    exit 1
  else
    SCAN_STATUS=$?
    if [ "$SCAN_STATUS" -ne 1 ]; then
      echo "::error::Could not check model output for credentials"
      exit 1
    fi
  fi
}
check_credentials "$EVENTS"

# Disable GitHub workflow commands while printing untrusted model output.
echo "::stop-commands::$STOP"
jq -r 'select(.type == "error") | "Error: \(.error.message // .error.type)"' "$EVENTS" || true
jq -r 'select(.type == "step_finish") | .part
  | "Step: \(.reason), output tokens: \(.tokens.output), reasoning tokens: \(.tokens.reasoning)"' \
  "$EVENTS" || true
echo "::$STOP::"
if [ "$STATUS" -ne 0 ]; then
  echo "::error::The model run did not complete (exit status: $STATUS)"
  exit 1
fi
# OpenCode can assign different IDs to live and reconciled fragments. Read the
# completed message from the local session rather than guessing how to join them.
# Earlier text parts can be progress; the last completed text part is the answer.
FINAL_IDS=$(jq -nc 'last(inputs | select(.type == "text") | [.sessionID, .part.messageID]) // []' "$EVENTS")
if ! jq -e 'length == 2 and all(.[]; type == "string" and length > 0)' <<<"$FINAL_IDS" >/dev/null; then
  echo "::error::The model ended without an identifiable answer"
  exit 1
fi
SESSION_ID=$(jq -r '.[0]' <<<"$FINAL_IDS")
MESSAGE_ID=$(jq -r '.[1]' <<<"$FINAL_IDS")
# Session responses can contain large tool results. Limit both the API server
# and JSON parsing so recovering an answer cannot exhaust the runner.
if ! bash "$DIR/limit_memory_usage.sh" "$MEMORY_LIMIT" "$OOM_FILE" \
  timeout --kill-after=5s 60s bash -o pipefail -c '
    opencode api --standalone session.message.get --param "sessionID=$1" --param "messageID=$2" |
      jq -jer --arg id "$2" '"'"'
        select(.data.id == $id and .data.type == "assistant") |
        last(.data.content[] | select(.type == "text") | .text) // empty
      '"'"'
  ' _ "$SESSION_ID" "$MESSAGE_ID" >"$OUTPUT"; then
  if [ -f "$OOM_FILE" ]; then echo "memory_limit_exceeded=true" >>"$GITHUB_OUTPUT"; fi
  echo "::error::Could not recover the final answer from the OpenCode session"
  exit 1
fi
# A credential can be split across live events but present in the full answer.
check_credentials "$OUTPUT"
if ! [ -s "$OUTPUT" ] || ! grep -q '[^[:space:]]' "$OUTPUT"; then
  REASON=$(jq -nr 'last(inputs | select(.type == "step_finish") | .part.reason) // "none"' "$EVENTS")
  echo "::error::The model ended without an answer (finish reason: $REASON)"
  exit 1
fi

python3 "$DIR/extract_findings.py" "$OUTPUT" "$DATA_DIR/pr.diff" "$STAGE" \
  >"$RUNNER_TEMP/findings.json"
if [ -s "$RUNNER_TEMP/shared-guidance/notes.md" ]; then
  jq --rawfile notes "$RUNNER_TEMP/shared-guidance/notes.md" \
    '.summary += "\n" + ($notes | rtrimstr("\n"))' "$RUNNER_TEMP/findings.json" \
    >"$RUNNER_TEMP/findings.tmp"
  mv "$RUNNER_TEMP/findings.tmp" "$RUNNER_TEMP/findings.json"
fi
if jq -e '.verdict == "Review not completed"' "$RUNNER_TEMP/findings.json" >/dev/null; then
  echo "::group::Model answer"
  echo "::stop-commands::$STOP"
  cat "$OUTPUT"
  echo
  echo "::$STOP::"
  echo "::endgroup::"
fi
echo "::stop-commands::$STOP"
cat "$RUNNER_TEMP/findings.json"
echo "::$STOP::"
