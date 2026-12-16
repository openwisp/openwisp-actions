"""Test review inputs and incomplete model runs."""

import ast
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

SCRIPT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "reusable",
    "run_review.sh",
)
FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


class TestRunReview(unittest.TestCase):
    def test_failed_run_cannot_publish_partial_approval(self):
        event = {
            "type": "text",
            "part": {
                "text": json.dumps(
                    {
                        "verdict": "Ready to merge",
                        "title": "OK",
                        "summary": "Fine",
                        "comments": [],
                    }
                )
            },
        }
        root, result = self.run_review(event, status=1)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(os.path.exists(os.path.join(root, "findings.json")))
        with open(os.path.join(root, "events.jsonl")) as f:
            actual = json.load(f)
            self.assertEqual(actual["part"]["text"], event["part"]["text"])
        self.assertIn(b"The model run did not complete (exit status: 1)", result.stdout)

    def test_final_review_receives_base_branch_guidance(self):
        event = {"type": "text", "part": {"text": "not JSON"}}
        root, result = self.run_review(event, guidance=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        with open(os.path.join(root, "args")) as f:
            args = f.read().splitlines()
        self.assertIn(f"{root}/data/guidance.md", args)

    def test_passes_valid_effort_and_omits_unset_effort(self):
        event = {"type": "text", "part": {"text": "not JSON"}}
        for effort in ("", "xhigh"):
            with self.subTest(effort=effort):
                root, result = self.run_review(event, effort=effort)
                self.assertEqual(result.returncode, 0, result.stderr)
                with open(os.path.join(root, "args")) as f:
                    args = f.read().splitlines()
                expected = "provider/model#xhigh" if effort else "provider/model"
                self.assertEqual(args[args.index("--model") + 1], expected)
                self.assertIn("--standalone", args)
                self.assertNotIn("--auto", args)
                self.assertEqual(Path(root, "cwd").read_text().strip(), f"{root}/pr")

    def test_rejects_unsupported_effort_before_running_review(self):
        event = {"type": "text", "part": {"text": "not JSON"}}
        root, result = self.run_review(event, effort="max")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(os.path.exists(os.path.join(root, "args")))
        self.assertFalse(os.path.exists(os.path.join(root, "findings.json")))

    def test_rejects_missing_or_invalid_model_metadata(self):
        event = {"type": "text", "part": {"text": "not JSON"}}
        for metadata in (
            '{"data":[{"providerID":"other","id":"model","variants":[{"id":"xhigh"}]}]}',
            '{"data":[',
        ):
            with self.subTest(metadata=metadata):
                root, result = self.run_review(event, effort="xhigh", metadata=metadata)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(os.path.exists(os.path.join(root, "args")))

    def test_finds_variants_for_selected_model_in_provider_catalog(self):
        event = {"type": "text", "part": {"text": "not JSON"}}
        metadata = json.dumps(
            {
                "data": [
                    {
                        "providerID": "provider",
                        "id": "other",
                        "variants": [{"id": "high"}],
                    },
                    {
                        "providerID": "provider",
                        "id": "model",
                        "variants": [{"id": "xhigh"}],
                    },
                ]
            }
        )
        root, result = self.run_review(event, effort="xhigh", metadata=metadata)
        self.assertEqual(result.returncode, 0, result.stderr)
        with open(os.path.join(root, "args")) as f:
            self.assertIn("--model\nprovider/model#xhigh\n", f.read())

    def run_review(
        self,
        event,
        status=0,
        guidance=False,
        effort="",
        metadata=None,
        ci_results=False,
        auth=None,
        grep_script=None,
        model="provider/model",
        wait_file=None,
        start_event=None,
        allow_env_files=False,
        oom=False,
        oom_kill=None,
        memory_peak="",
        skills=None,
        stage="final-review",
        ignore_config=False,
        large_file=None,
        canonical_text=None,
        session_status=0,
        expected_session="ses_test",
        canonical_parts=None,
    ):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = directory.name
        for name in ("bin", "pr", "data", "shared-guidance"):
            os.mkdir(os.path.join(root, name))
        if auth is not None:
            auth_dir = os.path.join(root, "opencode-data")
            os.makedirs(auth_dir)
            with open(
                os.path.join(root, "opencode-data", "credentials.json"), "w"
            ) as f:
                if isinstance(auth, str):
                    f.write(auth)
                else:
                    json.dump(
                        [{"integrationID": model.split("/")[0], "value": auth}], f
                    )
        files = ["pr.diff", "context.json", "history.json"]
        if guidance:
            files.append("guidance.md")
        if ci_results:
            files.append("ci-results.json")
        if stage == "review":
            files.append("threat-model.rst")
        for name in files:
            with open(os.path.join(root, "data", name), "w") as f:
                if name == large_file:
                    f.write("x" * (10 * 1024 * 1024 + 1) + "END")
                else:
                    f.write("guidance")
        with open(os.path.join(root, "shared-guidance", "guidance.md"), "w") as f:
            f.write("")
        fake = os.path.join(root, "bin", "opencode")
        shutil.copyfile(Path(__file__).parent / "fixtures" / "fake_opencode.sh", fake)
        os.chmod(fake, 0o755)
        # Only the test subprocess uses this temporary sudo; system sudo is unchanged.
        sudo = os.path.join(root, "bin", "sudo")
        shutil.copyfile(os.path.join(FIXTURES, "fake_sudo.sh"), sudo)
        os.chmod(sudo, 0o755)
        if grep_script:
            grep = os.path.join(root, "bin", "grep")
            with open(grep, "w") as f:
                f.write(grep_script)
            os.chmod(grep, 0o755)
        events = event if isinstance(event, list) else [event]
        events = [json.loads(json.dumps(item)) for item in events]
        for item in events:
            item.setdefault("sessionID", "ses_test")
            if item.get("type") == "text":
                item["part"].setdefault("id", "prt_test")
                item["part"].setdefault("messageID", "msg_test")
        if canonical_text is None:
            texts = [
                item["part"]["text"] for item in events if item.get("type") == "text"
            ]
            canonical_text = texts[-1] if texts else ""
        env = {
            **os.environ,
            "PATH": f"{root}/bin:{os.environ['PATH']}",
            "RUNNER_TEMP": root,
            "PR_DIR": f"{root}/pr",
            "DATA_DIR": f"{root}/data",
            "MODEL": model,
            "EFFORT": effort,
            "MODEL_METADATA": metadata
            or '{"data":[{"providerID":"provider","id":"model","variants":[{"id":"xhigh"}]}]}',
            "SKILLS": json.dumps({"data": skills or []}),
            "IGNORE_CONFIG": "1" if ignore_config else "",
            "STAGE": stage,
            "EVENT": "\n".join(map(json.dumps, events)),
            "CANONICAL_PARTS": json.dumps(
                canonical_parts
                if canonical_parts is not None
                else [{"type": "text", "text": canonical_text}]
            ),
            "EXPECTED_SESSION": expected_session,
            "SESSION_STATUS": str(session_status),
            "CANONICAL_MESSAGE_ID": next(
                (
                    item["part"]["messageID"]
                    for item in reversed(events)
                    if item.get("type") == "text"
                ),
                "",
            ),
            "MODEL_STATUS": str(status),
            "WAIT_FILE": wait_file or "",
            "START_EVENT": json.dumps(start_event) if start_event else "",
            "ALLOW_ENV_FILES": "true" if allow_env_files else "false",
            "GITHUB_OUTPUT": f"{root}/github-output",
            "OOM": "1" if oom else "0",
            "OOM_KILL": str(int(oom if oom_kill is None else oom_kill)),
            "MEMORY_PEAK": memory_peak,
        }
        if wait_file:
            process = subprocess.Popen(
                ["bash", SCRIPT],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            self.addCleanup(process.wait)
            self.addCleanup(process.stderr.close)
            self.addCleanup(process.stdout.close)
            return root, process
        return root, subprocess.run(["bash", SCRIPT], env=env, capture_output=True)

    TOOL_EVENT = {
        "type": "tool_use",
        "part": {
            "tool": "shell",
            "state": {"status": "completed", "input": {"command": "./runtests"}},
        },
    }

    def test_tool_calls_are_printed_while_the_review_runs(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        wait_file = os.path.join(directory.name, "finish")
        root, process = self.run_review(self.TOOL_EVENT, wait_file=wait_file)
        for line in process.stdout:
            if line == b"Tool: shell (completed) ./runtests\n":
                break
        else:
            self.fail("The tool call was not printed")
        self.assertFalse(
            os.path.exists(os.path.join(root, "model-finished")),
            "The tool call was printed only after the model run ended",
        )
        open(wait_file, "w").close()
        output = process.stdout.read()
        self.assertEqual(process.wait(timeout=30), 1)
        self.assertNotIn(b"Tool: shell", output, "The tool call was printed twice")

    def test_commands_are_printed_when_they_start(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        wait_file = os.path.join(directory.name, "finish")
        event = {"type": "text", "part": {"text": "not JSON"}}
        start = {"type": "tool_start", "args": ["-c", "./runtests"]}
        root, process = self.run_review(event, wait_file=wait_file, start_event=start)
        for line in process.stdout:
            if line == b"Started: ./runtests\n":
                break
        else:
            self.fail("The started command was not printed")
        self.assertFalse(
            os.path.exists(os.path.join(root, "model-finished")),
            "The command was printed only after the model run ended",
        )
        open(wait_file, "w").close()
        process.stdout.read()
        self.assertEqual(process.wait(timeout=30), 0)

    def test_command_start_and_tool_completion_are_printed(self):
        start = {"type": "tool_start", "args": ["-c", "./runtests"]}
        _, result = self.run_review(self.TOOL_EVENT, start_event=start)
        lines = result.stdout.decode().splitlines()
        self.assertIn("Started: ./runtests", lines)
        self.assertIn("Tool: shell (completed) ./runtests", lines)

    def test_tool_calls_are_printed_with_workflow_commands_disabled(self):
        _, result = self.run_review(self.TOOL_EVENT)
        lines = result.stdout.decode().splitlines()
        tool = lines.index("Tool: shell (completed) ./runtests")
        start = max(
            index
            for index, line in enumerate(lines[:tool])
            if line.startswith("::stop-commands::")
        )
        token = lines[start].removeprefix("::stop-commands::")
        self.assertIn(f"::{token}::", lines[tool:])

    def test_tool_call_containing_a_credential_is_hidden(self):
        event = {
            "type": "tool_use",
            "part": {
                "tool": "shell",
                "state": {
                    "status": "completed",
                    "input": {"command": "echo access-secret"},
                },
            },
        }
        _, result = self.run_review(event, auth={"access": "access-secret"})
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(b"access-secret", result.stdout)
        self.assertIn(b"Tool call hidden: it contains a credential", result.stdout)
        self.assertIn(b"The model output contains a credential", result.stdout)

    def test_tool_call_containing_an_api_key_is_hidden(self):
        event = {
            "type": "tool_use",
            "part": {
                "tool": "shell",
                "state": {
                    "status": "completed",
                    "input": {"command": "echo api-secret"},
                },
            },
        }
        _, result = self.run_review(event, auth={"type": "api", "key": "api-secret"})
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(b"api-secret", result.stdout)
        self.assertIn(b"Tool call hidden: it contains a credential", result.stdout)
        self.assertIn(b"The model output contains a credential", result.stdout)

    def test_tool_calls_are_not_printed_without_copilot_credentials(self):
        root, result = self.run_review(self.TOOL_EVENT, model="github-copilot/model")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(b"./runtests", result.stdout)
        self.assertFalse(Path(root, "args").exists())

    def test_resource_usage_is_printed_before_the_review(self):
        _, result = self.run_review(self.TOOL_EVENT)
        lines = result.stdout.decode().splitlines()
        resources = [
            index for index, line in enumerate(lines) if line.startswith("Resources: ")
        ]
        self.assertTrue(resources, "The resource usage was not printed")
        self.assertRegex(
            lines[resources[0]],
            r"^Resources: memory \d+/\d+ MiB used, \d+ MiB available, "
            r"disk \d+ MiB free, \d+ processes$",
        )

    def test_ci_results_are_available_when_present(self):
        event = {"type": "text", "part": {"text": "not JSON"}}
        root, result = self.run_review(event, ci_results=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        with open(os.path.join(root, "args")) as f:
            self.assertIn(f"{root}/data/ci-results.json", f.read().splitlines())

    def test_env_files_are_readable_only_when_allowed(self):
        event = {"type": "text", "part": {"text": "not JSON"}}
        for allowed in (False, True):
            with self.subTest(allowed=allowed):
                root, result = self.run_review(event, allow_env_files=allowed)
                self.assertEqual(result.returncode, 0, result.stderr)
                with open(os.path.join(root, "config.json")) as f:
                    config = json.load(f)
                rules = {
                    (rule["action"], rule["resource"]): rule["effect"]
                    for rule in config["permissions"]
                }
                for pattern in ("*.env", "*.env.*"):
                    self.assertEqual(
                        rules["read", pattern], "allow" if allowed else "deny"
                    )
                self.assertEqual(rules["external_directory", "*"], "deny")
                self.assertEqual(rules["*", "*"], "deny")
                self.assertEqual(rules["shell", "*"], "deny")
                self.assertEqual(rules["shell", "./runtests"], "allow")
                self.assertEqual(config["shell"], "/usr/local/bin/ai-review-shell")
                for action in ("skill.use", "plugin.use", "mcp.use"):
                    self.assertIn(
                        {"action": action, "effect": "deny", "resource": "*"},
                        config["policies"],
                    )

    def test_only_allowlisted_repositories_read_env_files(self):
        path = os.path.join(
            os.path.dirname(__file__), "../../../workflows/reusable-bot-ai-review.yml"
        )
        with open(path) as f:
            steps = yaml.safe_load(f)["jobs"]["review"]["steps"]
        step = next(item for item in steps if item.get("name") == "Run review")
        self.assertEqual(
            step["env"]["ALLOW_ENV_FILES"],
            "${{ contains(fromJSON('[\"openwisp/docker-openwisp\"]'), github.repository) }}",
        )

    def test_failed_model_run_logs_error_event(self):
        event = {
            "type": "error",
            "error": {"type": "unknown", "message": "Provider unavailable"},
        }
        root, result = self.run_review(event, status=1)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"Error: Provider unavailable", result.stdout)
        self.assertFalse(os.path.exists(os.path.join(root, "findings.json")))

    def test_failed_model_run_does_not_log_access_token(self):
        event = {"type": "error", "error": {"message": "access-secret"}}
        _, result = self.run_review(
            event,
            status=1,
            auth={"refresh": "refresh-secret", "access": "access-secret"},
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"The model output contains a credential", result.stdout)
        self.assertNotIn(b"access-secret", result.stdout)

    def test_malformed_auth_stops_before_logging_model_output(self):
        event = {"type": "error", "error": {"data": {"message": "secret-value"}}}
        root, result = self.run_review(event, status=1, auth='{"access":"secret-value"')
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(b"secret-value", result.stdout)
        self.assertIn(b"Could not check model output for credentials", result.stdout)
        self.assertFalse(Path(root, "opencode-data").exists())

    def test_credential_scan_does_not_put_token_in_arguments(self):
        event = {"type": "error", "error": {"data": {"message": "access-secret"}}}
        root, result = self.run_review(
            event,
            status=1,
            auth={"access": "access-secret"},
            grep_script='#!/bin/sh\nprintf "%s\\n" "$@" >"$RUNNER_TEMP/grep-args"\nexec /usr/bin/grep "$@"\n',
        )
        self.assertIn(b"The model output contains a credential", result.stdout)
        with open(os.path.join(root, "grep-args")) as f:
            self.assertNotIn("access-secret", f.read())

    def test_credential_scan_error_stops_before_logging_model_output(self):
        event = {"type": "error", "error": {"data": {"message": "provider message"}}}
        _, result = self.run_review(
            event,
            status=1,
            auth={"access": "access-secret"},
            grep_script="#!/bin/sh\nexit 2\n",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"Could not check model output for credentials", result.stdout)
        self.assertNotIn(b"provider message", result.stdout)

    def test_nonmatching_credentials_allow_failed_run_diagnostics(self):
        event = {
            "type": "error",
            "error": {"type": "unknown", "message": "Provider unavailable"},
        }
        _, result = self.run_review(
            event,
            status=1,
            auth={"refresh": "refresh-secret", "access": "access-secret"},
            model="github-copilot/model",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"Error: Provider unavailable", result.stdout)
        self.assertIn(b"The model run did not complete", result.stdout)

    def test_missing_copilot_credentials_stop_before_logging(self):
        event = {"type": "error", "error": {"data": {"message": "secret-value"}}}
        for auth in (None, "", "   ", "{}", '{"other": {"access": "other-token"}}'):
            with self.subTest(auth=auth):
                _, result = self.run_review(
                    event, status=1, auth=auth, model="github-copilot/model"
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(
                    b"Could not check model output for credentials", result.stdout
                )
                self.assertNotIn(b"secret-value", result.stdout)

    def test_resource_monitor_reports_memory_and_process_ids_without_commands(self):
        script = os.path.join(os.path.dirname(SCRIPT), "monitor_resources.sh")
        result = subprocess.run(
            ["bash", script, "999999999", "1"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stdout, r"memory \d+/\d+ MiB used, \d+ MiB available")
        self.assertRegex(
            result.stdout,
            r"Processes by RSS \(PID/PPID/KiB/name, review PID 999999999\):"
            r"(?: \d+/\d+/\d+/(?:other|bash|bun|node|opencode|python3|sh|timeout))+",
        )

    def test_resource_monitor_hides_unrecognized_process_names(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        fake_ps = os.path.join(directory.name, "ps")
        with open(fake_ps, "w") as f:
            f.write(
                "#!/bin/sh\n"
                "printf '123 1 8000 secret-name\\n124 1 4000 python3\\n'\n"
            )
        os.chmod(fake_ps, 0o755)
        script = os.path.join(os.path.dirname(SCRIPT), "monitor_resources.sh")
        result = subprocess.run(
            ["bash", script, "999999999", "1"],
            env={**os.environ, "PATH": f"{directory.name}:{os.environ['PATH']}"},
            capture_output=True,
            text=True,
            timeout=3,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("123/1/8000/other 124/1/4000/python3", result.stdout)
        self.assertNotIn("secret-name", result.stdout)

    def test_resource_monitor_selects_five_largest_processes(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        fake_ps = os.path.join(directory.name, "ps")
        with open(fake_ps, "w") as f:
            f.write(
                "#!/bin/sh\n"
                'case "$*" in\n'
                "  *--sort=-rss*)\n"
                "    printf '1 0 6000 node\\n2 0 5000 bun\\n3 0 4000 bash\\n"
                "4 0 3000 python3\\n5 0 2000 sh\\n6 0 1000 timeout\\n';;\n"
                "  *) printf '6 0 1000 timeout\\n1 0 6000 node\\n"
                "2 0 5000 bun\\n3 0 4000 bash\\n4 0 3000 python3\\n"
                "5 0 2000 sh\\n';;\n"
                "esac\n"
            )
        os.chmod(fake_ps, 0o755)
        script = os.path.join(os.path.dirname(SCRIPT), "monitor_resources.sh")
        result = subprocess.run(
            ["bash", script, "999999999", "1"],
            env={**os.environ, "PATH": f"{directory.name}:{os.environ['PATH']}"},
            capture_output=True,
            text=True,
            timeout=3,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "1/0/6000/node 2/0/5000/bun 3/0/4000/bash " "4/0/3000/python3 5/0/2000/sh",
            result.stdout,
        )
        self.assertNotIn("6/0/1000/timeout", result.stdout)

    def test_only_confirmed_oom_reports_memory_failure(self):
        event = {"type": "text", "part": {"text": "partial answer"}}
        for oom in (False, True):
            with self.subTest(oom=oom):
                root, result = self.run_review(event, status=137, oom=oom)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(os.path.exists(f"{root}/findings.json"))
                self.assertFalse(Path(root, "opencode-data").exists())
                self.assertNotIn(b"50-minute limit", result.stdout)
                if oom:
                    self.assertIn(b"exceeded its memory limit", result.stdout)
                    with open(f"{root}/github-output") as output:
                        self.assertEqual(output.read(), "memory_limit_exceeded=true\n")
                else:
                    self.assertNotIn(b"exceeded its memory limit", result.stdout)
                    self.assertFalse(os.path.exists(f"{root}/github-output"))

    @unittest.skipUnless(
        os.environ.get("GITHUB_ACTIONS") == "true", "requires a hosted cgroup v2 runner"
    )
    def test_kernel_limits_memory_in_review_child_processes(self):
        script = os.path.join(os.path.dirname(SCRIPT), "limit_memory_usage.sh")
        memory_limit_bytes = 64 * 1024**2
        with tempfile.TemporaryDirectory() as root:
            marker = os.path.join(root, "oom")
            for size, oom in ((1, False), (192, True)):
                with self.subTest(oom=oom):
                    parent_finished = os.path.join(root, f"parent-finished-{size}")
                    # Run with a 64 MiB limit. A 1 MiB allocation leaves room for
                    # Python itself; 192 MiB clearly exceeds the limit.
                    # The markers show whether the limit was hit and the parent survived.
                    result = subprocess.run(
                        [
                            "bash",
                            script,
                            str(memory_limit_bytes),
                            marker,
                            sys.executable,
                            os.path.join(FIXTURES, "memory_child.py"),
                            str(size),
                            parent_finished,
                        ],
                        capture_output=True,
                        timeout=15,
                    )
                    self.assertEqual(result.returncode == 0, not oom, result.stderr)
                    self.assertEqual(os.path.exists(marker), oom)
                    self.assertEqual(os.path.exists(parent_finished), not oom)

    def test_host_oom_kill_is_not_reported_as_review_memory_limit(self):
        event = {"type": "text", "part": {"text": "partial answer"}}
        root, result = self.run_review(event, status=137, oom_kill=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(b"exceeded its memory limit", result.stdout)
        self.assertFalse(os.path.exists(f"{root}/github-output"))

    def test_reports_memory_limit_and_available_peak_to_stderr(self):
        event = {"type": "text", "part": {"text": "answer"}}
        for peak in ("", str(128 * 1024**2)):
            with self.subTest(peak=peak):
                _, result = self.run_review(event, memory_peak=peak)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(b"Review memory limit:", result.stderr)
                if peak:
                    self.assertIn(b"peak: 128 MiB", result.stderr)
                else:
                    self.assertNotIn(b"peak:", result.stderr)

    def test_aborts_if_skills_are_loaded(self):
        root, result = self.run_review(self.TOOL_EVENT, skills=[{"id": "untrusted"}])
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(Path(root, "args").exists())

    def test_free_reviews_use_last_answer_and_stage_inputs(self):
        events = [
            {"type": "text", "part": {"text": "Checking"}},
            self.TOOL_EVENT,
            {"type": "text", "part": {"text": "final answer"}},
            {
                "type": "step_finish",
                "part": {"reason": "stop", "tokens": {"output": 8, "reasoning": 1}},
            },
        ]
        for stage in ("review", "security-review", "final-review"):
            with self.subTest(stage=stage):
                root, result = self.run_review(
                    events,
                    stage=stage,
                    model="opencode/deepseek-v4.1-flash-free",
                    guidance=True,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                args = Path(root, "args").read_text().splitlines()
                self.assertIn("opencode/deepseek-v4.1-flash-free", args)
                self.assertEqual(
                    f"{root}/data/threat-model.rst" in args, stage == "review"
                )
                self.assertEqual(
                    f"{root}/data/guidance.md" in args, stage != "security-review"
                )
                self.assertFalse(Path(root, "imported").exists())
                self.assertEqual(Path(root, "output.txt").read_text(), "final answer")
                self.assertIn(
                    b"Step: stop, output tokens: 8, reasoning tokens: 1", result.stdout
                )

    def test_copilot_import_and_cleanup(self):
        event = {"type": "text", "part": {"text": "not JSON"}}
        root, result = self.run_review(
            event, model="github-copilot/model", auth={"access": "example-token"}
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(Path(root, "imported").exists())
        self.assertFalse(Path(root, "opencode-data").exists())
        self.assertNotIn("example-token", Path(root, "args").read_text())

    def test_configure_copilot_credentials(self):
        script = Path(SCRIPT).with_name("configure_credentials.sh")
        with tempfile.TemporaryDirectory() as root:
            result = subprocess.run(
                ["bash", script],
                env={
                    **os.environ,
                    "RUNNER_TEMP": root,
                    "OPENCODE_AUTH": "example-token",
                },
                capture_output=True,
                check=True,
            )
            self.assertNotIn(b"example-token", result.stdout + result.stderr)
            path = Path(root, "opencode-data", "credentials.json")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            (credential,) = json.loads(path.read_text())
            self.assertEqual(credential["integrationID"], "github-copilot")
            self.assertTrue(credential["active"])
            self.assertEqual(credential["value"]["methodID"], "device")
            self.assertEqual(credential["value"]["access"], "example-token")
            self.assertEqual(credential["value"]["refresh"], "example-token")

    def test_ignored_sandbox_config_stops_before_model_call(self):
        root, result = self.run_review(self.TOOL_EVENT, ignore_config=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"sandbox configuration", result.stderr)
        self.assertFalse(Path(root, "args").exists())

    def test_missing_copilot_secret_reports_configuration_error(self):
        script = Path(SCRIPT).with_name("configure_credentials.sh")
        for token in ("", "  "):
            with self.subTest(token=token), tempfile.TemporaryDirectory() as root:
                result = subprocess.run(
                    ["bash", script],
                    env={**os.environ, "RUNNER_TEMP": root, "OPENCODE_AUTH": token},
                    capture_output=True,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(b"Configure OPENCODE_AUTH", result.stdout + result.stderr)

    def test_oversized_inputs_remain_available_without_attachments(self):
        event = {"type": "text", "part": {"text": "answer"}}
        for name in ("pr.diff", "history.json"):
            with self.subTest(name=name):
                root, result = self.run_review(event, large_file=name)
                self.assertEqual(result.returncode, 0, result.stderr)
                args = Path(root, "args").read_text()
                self.assertNotIn(f"--file\n{root}/data/{name}\n", args)
                self.assertIn(f"{root}/data/{name}", args)

    def test_oversized_long_line_can_be_read_at_byte_offsets(self):
        event = {"type": "text", "part": {"text": "answer"}}
        root, result = self.run_review(event, large_file="history.json")
        self.assertEqual(result.returncode, 0, result.stderr)
        prompt = Path(root, "args").read_text()
        command = next(
            line
            for line in prompt.splitlines()
            if "history.json" in line and line.endswith(" OFFSET")
        )
        args = shlex.split(command)
        self.assertEqual(args[:4], ["/usr/bin/python3", "-I", "-S", "-c"])
        config = json.loads(Path(root, "config.json").read_text())
        self.assertIn(
            {
                "action": "shell",
                "resource": "/usr/bin/python3 -I -S -c *",
                "effect": "allow",
            },
            config["permissions"],
        )
        fake_python = Path(root, "bin", "python3")
        fake_python.write_text("#!/bin/sh\nprintf tampered\n")
        fake_python.chmod(0o755)
        Path(root, "pr", "sitecustomize.py").write_text("print('tampered')\n")
        env = {
            **os.environ,
            "PATH": f"{root}/bin:{os.environ['PATH']}",
            "PYTHONPATH": f"{root}/pr",
        }
        data = Path(root, "data", "history.json").read_bytes()
        for offset in (0, len(data) // 2, len(data) - 3, len(data)):
            with self.subTest(offset=offset):
                result = subprocess.run(
                    [str(offset) if arg == "OFFSET" else arg for arg in args],
                    capture_output=True,
                    check=True,
                    env=env,
                )
                self.assertEqual(
                    ast.literal_eval(result.stdout.decode()),
                    data[offset:][:4096],
                )

    def test_retained_tool_outputs_are_readable_but_not_editable(self):
        event = {"type": "text", "part": {"text": "answer"}}
        root, result = self.run_review(event)
        self.assertEqual(result.returncode, 0, result.stderr)
        config = json.loads(Path(root, "config.json").read_text())
        rules = {
            (rule["action"], rule["resource"]): rule["effect"]
            for rule in config["permissions"]
        }
        paths = (
            f"{root}/opencode-data/opencode/tool-output/*",
            f"{root}/opencode-data/opencode/shell/*",
        )
        for path in paths:
            with self.subTest(path=path):
                self.assertEqual(rules["external_directory", path], "allow")
                self.assertEqual(rules["edit", path], "deny")
        self.assertEqual(rules["external_directory", "*"], "deny")

    def test_review_inputs_are_not_inlined_in_the_initial_prompt(self):
        event = {"type": "text", "part": {"text": "answer"}}
        root, result = self.run_review(event, guidance=True, ci_results=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        args = Path(root, "args").read_text().splitlines()
        self.assertNotIn("--file", args)
        for name in (
            "pr.diff",
            "guidance.md",
            "context.json",
            "history.json",
            "ci-results.json",
        ):
            self.assertIn(f"{root}/data/{name}", "\n".join(args))

    def test_reconciled_final_text_fragments_are_joined(self):
        answer = json.dumps(
            {
                "verdict": "Looks good",
                "title": "OK",
                "summary": "Fine",
                "comments": [],
                "security_perimeter": "NO",
            }
        )
        events = [
            {
                "type": "text",
                "part": {"id": "earlier", "messageID": "m", "text": "progress"},
            },
            {
                "type": "text",
                "part": {"id": "final", "messageID": "m", "text": answer[:20]},
            },
            {
                "type": "text",
                "part": {"id": "other", "messageID": "m", "text": "other"},
            },
            {
                "type": "text",
                "part": {"id": "final", "messageID": "m", "text": answer[20:]},
            },
        ]
        root, result = self.run_review(events, stage="review", canonical_text=answer)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(Path(root, "output.txt").read_text(), answer)
        self.assertEqual(
            json.loads(Path(root, "findings.json").read_text())["verdict"], "Looks good"
        )

    def test_reconciled_final_text_with_projected_id(self):
        answer = json.dumps(
            {
                "verdict": "Looks good",
                "title": "OK",
                "summary": "Fine",
                "comments": [],
                "security_perimeter": "NO",
            }
        )
        events = [
            {
                "type": "text",
                "part": {"id": "prt_live", "messageID": "msg_1", "text": answer[:20]},
            },
            {
                "type": "text",
                "part": {
                    "id": "prt_1_text-0",
                    "messageID": "msg_1",
                    "text": answer[20:],
                },
            },
        ]
        root, result = self.run_review(events, stage="review", canonical_text=answer)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(Path(root, "output.txt").read_text(), answer)
        self.assertEqual(
            json.loads(Path(root, "findings.json").read_text())["verdict"], "Looks good"
        )

    def test_reconstructed_answer_is_checked_for_split_credentials(self):
        events = [
            {
                "type": "text",
                "part": {"id": "prt_live", "messageID": "msg_1", "text": "access-"},
            },
            {
                "type": "text",
                "part": {"id": "prt_1_text-0", "messageID": "msg_1", "text": "secret"},
            },
        ]
        root, result = self.run_review(
            events, auth={"access": "access-secret"}, canonical_text="access-secret"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"The model output contains a credential", result.stdout)
        self.assertNotIn(b"access-secret", result.stdout)
        self.assertFalse(Path(root, "findings.json").exists())

    def test_session_recovery_failure_cannot_publish_partial_answer(self):
        event = {"type": "text", "part": {"text": "partial"}}
        root, result = self.run_review(event, session_status=1)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"Could not recover the final answer", result.stdout)
        self.assertFalse(Path(root, "findings.json").exists())

    def test_session_recovery_uses_the_final_session_and_last_text_part(self):
        events = [
            {
                "type": "text",
                "sessionID": "ses_old",
                "part": {"messageID": "msg_old", "text": "old"},
            },
            {
                "type": "text",
                "sessionID": "ses_final",
                "part": {"messageID": "msg_final", "text": "answer"},
            },
        ]
        parts = [
            {"type": "text", "text": "Earlier progress"},
            {"type": "text", "text": "The answer"},
        ]
        root, result = self.run_review(
            events, expected_session="ses_final", canonical_parts=parts
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(Path(root, "output.txt").read_text(), "The answer")

    def test_session_recovery_rejects_the_wrong_session(self):
        event = {"type": "text", "sessionID": "ses_wrong", "part": {"text": "partial"}}
        root, result = self.run_review(event, expected_session="ses_expected")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"Could not recover the final answer", result.stdout)
        self.assertFalse(Path(root, "findings.json").exists())
