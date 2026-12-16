#!/usr/bin/env bash
# Prepare the pull request files, diff, and base-branch guidance for review.
set -euo pipefail

DIR=$(dirname "$(realpath "$0")")
git fetch --no-tags origin "$HEAD_SHA"
git worktree add --detach "$PR_DIR" "$HEAD_SHA"
# Keep the model's copy detached from the trusted checkout's Git metadata.
rm "$PR_DIR/.git"
mkdir -p "$DATA_DIR"
git diff "$BASE_SHA...$HEAD_SHA" >"$DATA_DIR/pr.diff"
python3 "$DIR/guidance.py" "$BASE_SHA" "$HEAD_SHA" >"$DATA_DIR/guidance.md"
# OpenCode project discovery can run Mercurial outside the review shell.
# Remove PR-controlled metadata before it can load an hgrc hook or extension.
# Also prevent PR files from redirecting reads or supplying OpenCode settings or guidance.
find "$PR_DIR" -type l -delete
find "$PR_DIR" \( -name .hg -o -name .opencode -o -name opencode.json -o -name opencode.jsonc \
  -o -path '*/.agents/skills' -o -path '*/.claude/skills' \
  -o -name AGENTS.md -o -name CLAUDE.md -o -name CONTEXT.md \) -prune -exec rm -rf {} +
chmod -R a+rX,go-w "$PR_DIR"
