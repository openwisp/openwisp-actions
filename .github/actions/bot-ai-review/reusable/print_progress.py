"""Print the review's tool calls while it runs.

Follow the events files until the review process ends: commands when they
start, recorded by the sandbox shell, and tool calls when they end, reported
by OpenCode. The job log then shows the last command even if the runner is
lost while it runs.
The same credentials used for the final output scan arrive on stdin.
"""

import json
import os
import sys
import time

MAX_EVENT_BYTES = 1024 * 1024


def describe(event):
    if event.get("type") == "tool_start":
        args = event.get("args") or [""]
        return f"Started: {args[-1]}"
    part = event.get("part") or {}
    state = part.get("state") or {}
    inputs = state.get("input") or {}
    target = inputs.get("command") or inputs.get("url", "")
    return f"Tool: {part.get('tool')} ({state.get('status')}) {target}"


def running(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def parse(line):
    try:
        event = json.loads(line)
    except ValueError:
        return None
    if isinstance(event, dict) and event.get("type") in ("tool_start", "tool_use"):
        timestamp = event.get("timestamp")
        if not isinstance(timestamp, (int, float)):
            timestamp = 0
        return timestamp, describe(event)
    return None


def show(text, tokens):
    if any(token in text for token in tokens):
        return "Tool call hidden: it contains a credential"
    return text


def read_events(stream, partial, dropping):
    """Keep incomplete lines for the next read and discard oversized events."""
    events = []
    while line := stream.readline(MAX_EVENT_BYTES + 1):
        if dropping:
            if line.endswith(b"\n"):
                dropping = False
            continue
        if len(partial) + len(line) > MAX_EVENT_BYTES:
            # Progress runs outside the review cgroup, so a giant event must not
            # exhaust the runner while waiting for its terminating newline.
            events.append(
                (0, f"Progress event omitted: record exceeds {MAX_EVENT_BYTES} bytes")
            )
            partial = b""
            dropping = not line.endswith(b"\n")
            continue
        partial += line
        if line.endswith(b"\n"):
            event = parse(partial)
            partial = b""
            if event:
                events.append(event)
    return events, partial, dropping


def main():
    pid, *paths = sys.argv[1:]
    tokens = set(filter(None, sys.stdin.read().splitlines()))
    files = [open(path, "rb") for path in paths]
    # Process only complete lines, which OpenCode may write in parts.
    partial = [b""] * len(files)
    dropping = [False] * len(files)
    pending = []
    while True:
        # Check before the last read, so events written before the end are printed.
        ended = not running(int(pid))
        # Records are written as they happen: those over a second old are in the files.
        written = time.time() * 1000 - 1000
        for index, f in enumerate(files):
            events, partial[index], dropping[index] = read_events(
                f, partial[index], dropping[index]
            )
            # Only timestamps and descriptions are retained for ordering.
            pending.extend(events)
        # Print the records of both files in the order they happened, holding
        # each until any earlier record of the other file has been read.
        pending.sort(key=lambda item: item[0])
        while pending and (ended or pending[0][0] <= written):
            _, text = pending.pop(0)
            print(show(text, tokens), flush=True)
        if ended:
            break
        time.sleep(0.2)


if __name__ == "__main__":
    main()
