#!/usr/bin/env bash
# Configure OpenCode's GitHub Copilot credentials for the review.
set -euo pipefail

umask 077
AUTH_DIR="$RUNNER_TEMP/opencode-data"
mkdir -p "$AUTH_DIR"
# Only the GitHub Copilot workflow step calls this script. Other providers may
# use a different credential format or no credentials.
# OpenCode v2 imports Copilot's device token in both OAuth fields.
if ! jq -en '
  env.OPENCODE_AUTH | select(type == "string" and test("\\S")) |
  [{id: "cred_review", integrationID: "github-copilot", label: "AI review", active: true,
    value: {type: "oauth", methodID: "device", refresh: ., access: ., expires: 0}}]
' >"$AUTH_DIR/credentials.json"; then
  echo "::error::Configure OPENCODE_AUTH with a GitHub Copilot token."
  exit 1
fi
