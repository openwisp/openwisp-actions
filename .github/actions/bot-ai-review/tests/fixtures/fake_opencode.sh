#!/usr/bin/env bash
# Simulate the OpenCode v2 CLI and record the review session inputs.
set -euo pipefail
case "$1" in
  auth)
    [[ "$*" == "auth import --standalone" ]]
    jq -e 'length == 1' >/dev/null
    touch "$RUNNER_TEMP/imported"
    exit 0 ;;
  serve)
    [[ "$*" == *--stdio* && -n "$OPENCODE_PASSWORD" ]]
    echo '{"url":"http://127.0.0.1:12345"}'
    cat >/dev/null
    exit 0 ;;
  models)
    [[ "$*" == "models --server http://127.0.0.1:12345" ]]
    touch "$RUNNER_TEMP/catalog-ready"
    exit 0 ;;
  api)
    if [[ "$*" == *"session.message.get"* && "$*" == *"--standalone"* ]]; then
      [ "$SESSION_STATUS" -eq 0 ] || exit "$SESSION_STATUS"
      [[ " $* " == *" --param sessionID=$EXPECTED_SESSION "* ]]
      [[ " $* " == *" --param messageID=$CANONICAL_MESSAGE_ID "* ]]
      jq -nc --argjson parts "$CANONICAL_PARTS" --arg id "$CANONICAL_MESSAGE_ID" \
        '{data: {id: $id, type: "assistant", content: $parts}}'
      exit 0
    fi
    [[ "$*" == *"--server http://127.0.0.1:12345"* ]]
    # A cold location returns empty catalogs until its first activation.
    if [ ! -f "$RUNNER_TEMP/catalog-ready" ]; then echo '{"data":[]}'; exit 0; fi
    case "$2" in
      config.get)
        if [ -n "$IGNORE_CONFIG" ]; then echo '[]'; exit 0; fi
        jq '[{type: "document", info: .}]' "$XDG_CONFIG_HOME/opencode/opencode.json" ;;
      skill.list) echo "$SKILLS" ;;
      model.list) echo "$MODEL_METADATA" ;;
      *) exit 2 ;;
    esac
    exit 0 ;;
  run) ;;
  *) exit 2 ;;
esac
# Match the OpenCode v2 attachment size limit.
for ((index = 1; index <= $#; index++)); do
  if [ "${!index}" = "--file" ]; then
    next=$((index + 1))
    if [ "$(wc -c <"${!next}")" -gt 10485760 ]; then exit 1; fi
  fi
done
pwd >"$RUNNER_TEMP/cwd"
printf '%s\n' "$@" >"$RUNNER_TEMP/args"
cp "$XDG_CONFIG_HOME/opencode/opencode.json" "$RUNNER_TEMP/config.json"
if [ -n "$START_EVENT" ]; then
  printf '%s\n' "$START_EVENT" >>"$AI_REVIEW_STARTS"
fi
printf '%s\n' "$EVENT"
# Bound the wait so a missing progress line fails the test.
for _ in {1..300}; do
  if [ -z "$WAIT_FILE" ] || [ -e "$WAIT_FILE" ]; then break; fi
  sleep 0.1
done
touch "$RUNNER_TEMP/model-finished"
exit "$MODEL_STATUS"
