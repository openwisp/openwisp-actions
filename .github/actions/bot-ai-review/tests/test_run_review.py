"""Test review inputs and incomplete model runs."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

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
            self.assertEqual(json.load(f), event)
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
                if effort:
                    index = args.index("--variant")
                    self.assertEqual(args[index + 1], effort)
                else:
                    self.assertNotIn("--variant", args)

    def test_rejects_unsupported_effort_before_running_review(self):
        event = {"type": "text", "part": {"text": "not JSON"}}
        root, result = self.run_review(event, effort="max")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(os.path.exists(os.path.join(root, "args")))
        self.assertFalse(os.path.exists(os.path.join(root, "findings.json")))

    def test_rejects_missing_or_invalid_model_metadata(self):
        event = {"type": "text", "part": {"text": "not JSON"}}
        for metadata in ('other/model\n{"variants":{"xhigh":{}}}', "provider/model\n{"):
            with self.subTest(metadata=metadata):
                root, result = self.run_review(event, effort="xhigh", metadata=metadata)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(os.path.exists(os.path.join(root, "args")))

    def test_finds_variants_for_selected_model_in_provider_catalog(self):
        event = {"type": "text", "part": {"text": "not JSON"}}
        metadata = (
            'provider/other\n{"variants": {"high": {}}}\n'
            'provider/model\n{\n  "variants": {"xhigh": {}}\n}\n'
            'provider/last\n{"variants": {}}\n'
        )
        root, result = self.run_review(event, effort="xhigh", metadata=metadata)
        self.assertEqual(result.returncode, 0, result.stderr)
        with open(os.path.join(root, "args")) as f:
            self.assertIn("--variant\nxhigh\n", f.read())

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
        split_event=False,
        rotated_auth=None,
        refreshed_auth=None,
        allow_env_files=False,
        oom=False,
        oom_kill=None,
        memory_peak="",
    ):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = directory.name
        for name in ("bin", "pr", "data", "shared-guidance"):
            os.mkdir(os.path.join(root, name))
        if auth is not None:
            auth_dir = os.path.join(root, "opencode-data", "opencode")
            os.makedirs(auth_dir)
            with open(os.path.join(auth_dir, "auth.json"), "w") as f:
                if isinstance(auth, str):
                    f.write(auth)
                else:
                    json.dump({model.split("/")[0]: auth}, f)
        files = ["pr.diff", "context.json", "history.json"]
        if guidance:
            files.append("guidance.md")
        if ci_results:
            files.append("ci-results.json")
        for name in files:
            with open(os.path.join(root, "data", name), "w") as f:
                f.write("guidance")
        with open(os.path.join(root, "shared-guidance", "guidance.md"), "w") as f:
            f.write("")
        fake = os.path.join(root, "bin", "opencode")
        with open(fake, "w") as f:
            f.write(
                "#!/bin/sh\n"
                "if [ \"$1\" = debug ]; then echo '[]'; exit 0; fi\n"
                'if [ "$1" = models ]; then\n'
                '  if [ "${3:-}" = --verbose ]; then printf "%s\\n" "$MODEL_METADATA"; fi\n'
                "  exit 0\n"
                "fi\n"
                'printf \'%s\\n\' "$@" >"$RUNNER_TEMP/args"\n'
                'cp "$OPENCODE_CONFIG" "$RUNNER_TEMP/config.json"\n'
                # Stand in for OpenCode replacing a token before reporting a tool call.
                'if [ -n "${ROTATED_AUTH:-}" ]; then\n'
                '  printf \'%s\' "$ROTATED_AUTH" >"$XDG_DATA_HOME/opencode/auth.json"\n'
                "fi\n"
                # Stand in for the sandbox shell recording a command as it starts,
                # optionally while OpenCode has written only part of an event.
                'if [ -n "${SPLIT_EVENT:-}" ]; then\n'
                "  half=$((${#EVENT} / 2))\n"
                '  printf \'%s\' "$EVENT" | cut -c "1-$half" | tr -d "\\n"\n'
                "  sleep 1.5\n"
                "fi\n"
                'if [ -n "${START_EVENT:-}" ]; then\n'
                '  printf \'%s\\n\' "$START_EVENT" >>"$AI_REVIEW_STARTS"\n'
                "fi\n"
                # Stand in for OpenCode replacing the token again before the next event.
                'if [ -n "${REFRESHED_AUTH:-}" ]; then\n'
                "  sleep 1\n"
                '  printf \'%s\' "$REFRESHED_AUTH" >"$XDG_DATA_HOME/opencode/auth.json"\n'
                "fi\n"
                'if [ -n "${SPLIT_EVENT:-}" ]; then\n'
                "  sleep 1.5\n"
                '  printf \'%s\' "$EVENT" | cut -c "$((half + 1))-"\n'
                "else\n"
                "  printf '%s\\n' \"$EVENT\"\n"
                "fi\n"
                # Give up after 30 seconds, so a missing tool call fails the test.
                "i=0\n"
                'while [ -n "${WAIT_FILE:-}" ] && [ ! -e "$WAIT_FILE" ] && [ "$i" -lt 300 ]; do\n'
                "  sleep 0.1; i=$((i + 1))\n"
                "done\n"
                'touch "$RUNNER_TEMP/model-finished"\n'
                'exit "$MODEL_STATUS"\n'
            )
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
        env = {
            **os.environ,
            "PATH": f"{root}/bin:{os.environ['PATH']}",
            "RUNNER_TEMP": root,
            "PR_DIR": f"{root}/pr",
            "DATA_DIR": f"{root}/data",
            "MODEL": model,
            "EFFORT": effort,
            "MODEL_METADATA": metadata or 'provider/model\n{"variants":{"xhigh":{}}}',
            "STAGE": "final-review",
            "EVENT": json.dumps(event),
            "MODEL_STATUS": str(status),
            "WAIT_FILE": wait_file or "",
            "START_EVENT": json.dumps(start_event) if start_event else "",
            "SPLIT_EVENT": "1" if split_event else "",
            "ROTATED_AUTH": json.dumps(rotated_auth) if rotated_auth else "",
            "REFRESHED_AUTH": json.dumps(refreshed_auth) if refreshed_auth else "",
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
            "tool": "bash",
            "state": {"status": "completed", "input": {"command": "./runtests"}},
        },
    }

    def test_tool_calls_are_printed_while_the_review_runs(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        wait_file = os.path.join(directory.name, "finish")
        root, process = self.run_review(self.TOOL_EVENT, wait_file=wait_file)
        for line in process.stdout:
            if line == b"Tool: bash (completed) ./runtests\n":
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
        self.assertNotIn(b"Tool: bash", output, "The tool call was printed twice")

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

    def test_command_starting_while_an_event_is_written_is_printed(self):
        start = {"type": "tool_start", "args": ["-c", "./runtests"]}
        _, result = self.run_review(
            self.TOOL_EVENT, start_event=start, split_event=True
        )
        lines = result.stdout.decode().splitlines()
        self.assertIn("Started: ./runtests", lines)
        self.assertIn("Tool: bash (completed) ./runtests", lines)

    def test_tool_calls_are_printed_with_workflow_commands_disabled(self):
        _, result = self.run_review(self.TOOL_EVENT)
        lines = result.stdout.decode().splitlines()
        tool = lines.index("Tool: bash (completed) ./runtests")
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
                "tool": "bash",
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
                "tool": "bash",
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

    def test_tool_call_containing_a_replaced_token_is_hidden(self):
        event = {
            "type": "tool_use",
            "part": {
                "tool": "bash",
                "state": {
                    "status": "completed",
                    "input": {"command": "echo old-secret"},
                },
            },
        }
        _, result = self.run_review(
            event,
            auth={"access": "old-secret"},
            rotated_auth={"provider": {"access": "new-secret"}},
        )
        self.assertNotIn(b"old-secret", result.stdout)
        self.assertIn(b"Tool call hidden: it contains a credential", result.stdout)

    def test_token_replaced_between_events_is_hidden(self):
        event = {
            "type": "tool_use",
            "part": {
                "tool": "bash",
                "state": {
                    "status": "completed",
                    "input": {"command": "echo second-secret"},
                },
            },
        }
        start = {"type": "tool_start", "args": ["-c", "./runtests"]}
        _, result = self.run_review(
            event,
            auth={"access": "first-secret"},
            rotated_auth={"provider": {"access": "second-secret"}},
            start_event=start,
            refreshed_auth={"provider": {"access": "third-secret"}},
        )
        self.assertIn(b"Started: ./runtests", result.stdout)
        self.assertNotIn(b"second-secret", result.stdout)
        self.assertIn(b"Tool call hidden: it contains a credential", result.stdout)

    def test_tool_calls_are_not_printed_without_copilot_credentials(self):
        _, result = self.run_review(self.TOOL_EVENT, model="github-copilot/model")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(b"./runtests", result.stdout)
        self.assertIn(
            b"Tool call hidden: the credentials could not be read",
            result.stdout,
        )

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

    def test_ci_results_are_attached_when_available(self):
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
                    permission = json.load(f)["permission"]
                self.assertEqual(
                    permission.get("read", {}).get("*.env"),
                    "allow" if allowed else None,
                )
                self.assertEqual(permission["external_directory"]["*"], "deny")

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
            "error": {"data": {"message": "Provider unavailable"}},
        }
        root, result = self.run_review(event, status=1)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"Error: Provider unavailable", result.stdout)
        self.assertFalse(os.path.exists(os.path.join(root, "findings.json")))

    def test_failed_model_run_does_not_log_access_token(self):
        event = {"type": "error", "error": {"data": {"message": "access-secret"}}}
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
        self.assertFalse(os.path.exists(f"{root}/opencode-data/opencode/auth.json"))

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

    def test_replaced_token_in_model_output_is_not_logged(self):
        start = {"type": "tool_start", "args": ["-c", "./runtests"]}
        for token in ("first-secret", "second-secret"):
            with self.subTest(token=token):
                event = {"type": "error", "error": {"data": {"message": token}}}
                _, result = self.run_review(
                    event,
                    status=1,
                    auth={"access": "first-secret"},
                    rotated_auth={"provider": {"access": "second-secret"}},
                    start_event=start,
                    refreshed_auth={"provider": {"access": "third-secret"}},
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn(token.encode(), result.stdout)
                self.assertIn(b"The model output contains a credential", result.stdout)

    def test_nonmatching_credentials_allow_failed_run_diagnostics(self):
        event = {
            "type": "error",
            "error": {"data": {"message": "Provider unavailable"}},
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
