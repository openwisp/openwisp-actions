"""Test that progress logging stays ordered and hides credentials."""

import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

SCRIPT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "reusable",
    "print_progress.py",
)


def write(path, record):
    with open(path, "a") as f:
        f.write(json.dumps(record) + "\n")


def start(command, timestamp=None):
    record = {"type": "tool_start", "args": ["-c", command]}
    if timestamp is not None:
        record["timestamp"] = timestamp
    return record


def completion(command, timestamp):
    state = {"status": "completed", "input": {"command": command}}
    part = {"tool": "shell", "state": state}
    return {"type": "tool_use", "timestamp": timestamp, "part": part}


class TestPrintProgress(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = directory.name
        self.starts = os.path.join(self.root, "starts.jsonl")
        self.events = os.path.join(self.root, "events.jsonl")
        for path in (self.starts, self.events):
            open(path, "w").close()

    def follow(self, review, token=""):
        process = subprocess.Popen(
            [
                sys.executable,
                SCRIPT,
                str(review.pid),
                self.starts,
                self.events,
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        process.stdin.write(token)
        process.stdin.close()
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.wait, timeout=10)
        self.addCleanup(process.kill)
        return process

    def review(self):
        # Stands in for the review: the printer exits when it ends, at the latest
        # after 30 seconds, so a missing line cannot block the test.
        review = subprocess.Popen(["sleep", "30"])
        self.addCleanup(review.wait)
        self.addCleanup(review.kill)
        return review

    def test_command_containing_the_token_is_hidden(self):
        review = self.review()
        process = self.follow(review, token="secret-token")

        def check(command):
            write(self.events, start(command))
            return process.stdout.readline()

        self.assertEqual(check("./runtests"), "Started: ./runtests\n")
        self.assertEqual(
            check("echo secret-token"),
            "Tool call hidden: it contains a credential\n",
        )
        review.kill()
        review.wait()
        self.assertEqual(process.wait(timeout=10), 0)

    def test_records_read_in_one_pass_are_printed_in_order(self):
        write(self.starts, start("./first", 1))
        write(self.starts, start("./second", 3))
        write(self.events, completion("./first", 2))
        # All records are read in one pass, as when commands end quickly.
        review = subprocess.Popen(["true"])
        review.wait()
        process = self.follow(review)
        self.assertEqual(
            process.stdout.read().splitlines(),
            [
                "Started: ./first",
                "Tool: shell (completed) ./first",
                "Started: ./second",
            ],
        )

    def test_records_read_in_later_passes_are_printed_in_order(self):
        now = int(time.time() * 1000)
        write(self.starts, start("./first", now - 3000))
        # Later than now, so a slow test run cannot print it before the completion.
        write(self.starts, start("./second", now + 2000))
        process = self.follow(self.review())
        self.assertEqual(process.stdout.readline(), "Started: ./first\n")
        # The completion was read after the start of the next command.
        write(self.events, completion("./first", now - 2000))
        self.assertEqual(
            [process.stdout.readline(), process.stdout.readline()],
            ["Tool: shell (completed) ./first\n", "Started: ./second\n"],
        )

    def test_pending_tool_event_keeps_only_progress_details(self):
        spec = importlib.util.spec_from_file_location("print_progress", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        event = completion("./runtests", 123)
        event["part"]["state"]["output"] = "large output " * 10000
        self.assertEqual(
            module.parse(json.dumps(event)),
            (123, "Tool: shell (completed) ./runtests"),
        )

    def test_partial_event_is_buffered_until_complete(self):
        spec = importlib.util.spec_from_file_location("print_progress", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        raw = json.dumps(completion("./runtests", 123)).encode()
        stream = io.BytesIO(raw[:20])
        pending, partial, dropping = module.read_events(stream, b"", False)
        self.assertEqual(pending, [])
        self.assertEqual(partial, raw[:20])
        self.assertFalse(dropping)
        stream.write(raw[20:] + b"\n")
        stream.seek(20)
        pending, partial, dropping = module.read_events(stream, partial, dropping)
        self.assertEqual(pending, [(123, "Tool: shell (completed) ./runtests")])
        self.assertEqual(partial, b"")
        self.assertFalse(dropping)

    def test_oversized_event_is_discarded_until_newline(self):
        spec = importlib.util.spec_from_file_location("print_progress", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.MAX_EVENT_BYTES = 256
        stream = io.BytesIO(b"x" * 300)
        pending, partial, dropping = module.read_events(stream, b"", False)
        self.assertEqual(
            pending, [(0, "Progress event omitted: record exceeds 256 bytes")]
        )
        self.assertEqual(partial, b"")
        self.assertTrue(dropping)
        tail = (
            b"x" * 300
            + b"\n"
            + json.dumps(completion("./runtests", 123)).encode()
            + b"\n"
        )
        stream = io.BytesIO(tail)
        pending, partial, dropping = module.read_events(stream, partial, dropping)
        self.assertEqual(pending, [(123, "Tool: shell (completed) ./runtests")])
        self.assertEqual(partial, b"")
        self.assertFalse(dropping)
