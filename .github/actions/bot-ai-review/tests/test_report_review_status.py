"""Exercise check transitions and the dedicated checks-token boundary."""

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parents[1] / "reusable"
sys.path.insert(0, str(SCRIPTS))

import ci_requests  # noqa: E402
from ci_requests import (  # noqa: E402
    check_ci,
    coordinate,
    finish,
    parse_record,
    record_body,
    save_request_comment,
)
from report_review_status import update  # noqa: E402


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setenv("CHECKS_TOKEN", "checks-token")
    monkeypatch.setenv("GH_TOKEN", "companion-token")
    monkeypatch.setenv("REPOSITORY", "openwisp/repo")
    monkeypatch.setattr("ci_requests.STATE_KEY", b"test-key")
    return Mock(repository="openwisp/repo")


def request():
    return {
        "stage": "final-review",
        "head_sha": "a" * 40,
        "state": "waiting",
        "record_id": 9,
        "base_ref": "master",
    }


def test_waiting_then_failed_ci_reuses_check_and_can_approve(api):
    record = request()
    api.ci_run.return_value = {
        "id": 7,
        "run_attempt": 1,
        "status": "in_progress",
        "html_url": "https://github.com/openwisp/repo/actions/runs/7",
    }
    with patch(
        "report_review_status.subprocess.check_output", return_value='{"id": 55}'
    ) as gh:
        assert check_ci(api, 9, record, {})[0] == "waiting"
        payload = json.loads(gh.call_args.kwargs["input"])
        assert payload["status"] == "queued"
        assert payload["head_sha"] == "a" * 40
        assert payload["details_url"].endswith("/runs/7")
        assert "conclusion" not in payload
        assert gh.call_args.kwargs["env"]["GH_TOKEN"] == "checks-token"
        comment = {
            "id": 9,
            "performed_via_github_app": {"id": 42},
            "body": api.update.call_args.args[1],
        }
        record = parse_record(comment, 42)
        assert record["check_run_id"] == 55
        api.run_attempt.return_value = {
            **api.ci_run.return_value,
            "status": "completed",
            "conclusion": "failure",
        }
        assert check_ci(api, 9, record, {})[0] == "ready"
        assert "PATCH" in gh.call_args.args[0]
        api.comment.return_value = {**comment, "body": api.update.call_args.args[1]}
        api.pull.return_value = {
            "state": "open",
            "head": {"sha": "a" * 40},
            "base": {"ref": "master"},
        }
        finish(
            api,
            42,
            1,
            9,
            "success",
            "https://github.com/review/1",
            review_event="approve",
        )
        payload = json.loads(gh.call_args.kwargs["input"])
        assert payload["conclusion"] == "success"
        assert payload["details_url"] == "https://github.com/review/1"


def test_ready_request_returns_check_without_rereading_record(api):
    api.comments.return_value = []
    api.create.return_value = 9
    api.comment.side_effect = RuntimeError("record lookup must not be needed")
    api.pull.return_value = {
        "state": "open",
        "head": {"sha": "a" * 40},
        "base": {"ref": "master"},
    }
    api.ci_run.return_value = {
        "id": 7,
        "run_attempt": 1,
        "status": "completed",
        "conclusion": "success",
        "html_url": "https://github.com/openwisp/repo/actions/runs/7",
    }
    new = {key: request()[key] for key in ("stage", "head_sha", "base_ref")}
    with patch(
        "report_review_status.subprocess.check_output", return_value='{"id": 55}'
    ):
        result = coordinate(api, 42, "openwisp/repo", 17, new, None)
    assert result["record_id"] == 9
    assert result["check_run_id"] == 55
    api.comment.assert_not_called()


def test_resumed_request_returns_its_new_check(api):
    record = {**request(), "repository": "openwisp/repo", "pr_number": 17}
    api.comment.return_value = {
        "id": 9,
        "issue_url": "https://api.github.com/repos/openwisp/repo/issues/17",
        "performed_via_github_app": {"id": 42},
        "body": record_body(record, "Waiting for CI."),
    }
    api.pull.return_value = {
        "state": "open",
        "head": {"sha": "a" * 40},
        "base": {"ref": "master"},
    }
    api.ci_run.return_value = {
        "id": 7,
        "run_attempt": 1,
        "status": "completed",
        "conclusion": "success",
        "html_url": "https://github.com/openwisp/repo/actions/runs/7",
    }
    dispatch = {
        "id": 3,
        "body": "/ai-review-resume 9",
        "performed_via_github_app": {"id": 42},
    }
    with patch(
        "report_review_status.subprocess.check_output", return_value='{"id": 55}'
    ):
        result = coordinate(api, 42, "openwisp/repo", 17, None, dispatch)
    assert result["record_id"] == 9
    assert result["check_run_id"] == 55


@pytest.mark.parametrize(
    "run",
    [
        None,
        {
            "id": 7,
            "run_attempt": 1,
            "status": "completed",
            "conclusion": "startup_failure",
            "html_url": "https://github.com/openwisp/repo/actions/runs/7",
        },
    ],
)
def test_unusable_ci_finishes_without_approval(api, run):
    api.ci_run.return_value = run
    with patch(
        "report_review_status.subprocess.check_output", return_value='{"id": 55}'
    ) as gh:
        assert check_ci(api, 9, request(), {})[0] == "stopped"
        assert json.loads(gh.call_args.kwargs["input"])["conclusion"] == "neutral"


@pytest.mark.parametrize(
    "event,conclusion,oom",
    [
        ("approve", "success", False),
        ("request-changes", "failure", False),
        ("comment", "neutral", False),
        ("", "neutral", False),
        ("", "neutral", True),
    ],
)
def test_script_reports_review_outcome(tmp_path, event, conclusion, oom):
    gh = tmp_path / "gh"
    gh.write_text(
        "#!/usr/bin/env python3\nimport json, os, sys\n"
        "assert os.environ['GH_TOKEN'] == 'checks-token'\n"
        "assert sys.argv[3] == 'PATCH'\n"
        "payload = json.load(sys.stdin)\n"
        "with open(os.environ['PAYLOAD'], 'w') as f: json.dump(payload, f)\n"
        "print('{\"id\": 55}')\n"
    )
    gh.chmod(0o755)
    payload_path = tmp_path / "payload.json"
    result = subprocess.run(
        [sys.executable, str(SCRIPTS / "report_review_status.py")],
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "CHECKS_TOKEN": "checks-token",
            "GH_TOKEN": "companion-token",
            "REPOSITORY": "openwisp/repo",
            "CHECK_RUN_ID": "55",
            "CHECK_STATUS": "completed",
            "REVIEW_EVENT": event,
            "MEMORY_LIMIT_EXCEEDED": "true" if oom else "false",
            "RUN_URL": "https://github.com/run/1",
            "REVIEW_URL": "",
            "PAYLOAD": str(payload_path),
        },
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert not result.stdout
    payload = json.loads(payload_path.read_text())
    assert payload["status"] == "completed"
    assert payload["conclusion"] == conclusion
    assert ("exceeded its memory limit" in payload["output"]["summary"]) is oom
    assert ("exceeded its memory limit" in payload["output"]["title"]) is oom


@pytest.mark.parametrize("event,conclusion", [("", "neutral"), ("approve", "success")])
def test_closed_pr_preserves_only_an_already_published_verdict(api, event, conclusion):
    record = {**request(), "state": "reviewing", "check_run_id": 55}
    api.comment.return_value = {
        "id": 9,
        "performed_via_github_app": {"id": 42},
        "body": record_body(record, "Running"),
    }
    api.pull.return_value = {
        "state": "closed",
        "head": {"sha": "a" * 40},
        "base": {"ref": "master"},
    }
    with patch(
        "report_review_status.subprocess.check_output", return_value='{"id": 55}'
    ) as gh:
        finish(
            api,
            42,
            1,
            9,
            "success" if event else "skipped",
            "https://github.com/review/1" if event else "",
            review_event=event,
        )
        assert json.loads(gh.call_args.kwargs["input"])["conclusion"] == conclusion


def test_workflow_limits_check_permissions_to_progress_jobs():
    workflow = SCRIPTS.parents[2] / "workflows" / "reusable-bot-ai-review.yml"
    jobs = yaml.safe_load(workflow.read_text())["jobs"]
    assert not any("checks" in job["permissions"] for job in jobs.values())
    writers = set()
    for name, job in jobs.items():
        for step in job["steps"]:
            options = step.get("with", {})
            if options.get("permission-checks") == "write":
                assert set(options) == {"client-id", "private-key", "permission-checks"}
                assert step["continue-on-error"] is True
                writers.add(name)
            token = step.get("env", {}).get("CHECKS_TOKEN")
            if token:
                assert token == "${{ steps.checks-token.outputs.token }}"
    assert writers == {
        "gate",
        "acknowledge",
        "finish-ci-request",
        "finish-review-check",
    }
    for job in ("finish-ci-request", "finish-review-check"):
        assert "always()" in jobs[job]["if"]
        assert "acknowledge" in jobs[job]["needs"]
    assert all(
        "CHECKS_TOKEN" not in step.get("env", {}) for step in jobs["review"]["steps"]
    )


def test_finish_persists_request_when_check_update_fails(api, capsys):
    api.comment.return_value = {
        "id": 9,
        "performed_via_github_app": {"id": 42},
        "body": record_body(
            {**request(), "state": "reviewing", "check_run_id": 55}, "Running"
        ),
    }
    api.pull.return_value = {
        "state": "open",
        "head": {"sha": "a" * 40},
        "base": {"ref": "master"},
    }
    error = subprocess.CalledProcessError(1, "gh")
    with patch(
        "report_review_status.subprocess.check_output", side_effect=error
    ), patch("report_review_status.time.sleep"):
        finish(
            api,
            42,
            1,
            9,
            "success",
            "https://example.test/review/1",
            review_event="approve",
        )
    assert "Could not update the review check" in capsys.readouterr().err
    comment = {**api.comment.return_value, "body": api.update.call_args.args[1]}
    record = parse_record(comment, 42)
    assert record["state"] == "done"
    assert record["check_run_id"] == 55


def test_script_skips_missing_check(tmp_path):
    result = subprocess.run(
        [sys.executable, str(SCRIPTS / "report_review_status.py")],
        env={**os.environ, "PATH": str(tmp_path), "CHECK_RUN_ID": ""},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert not result.stdout


def test_finish_retries_transient_check_failure(api):
    api.comment.return_value = {
        "id": 9,
        "performed_via_github_app": {"id": 42},
        "body": record_body(
            {**request(), "state": "reviewing", "check_run_id": 55}, "Running"
        ),
    }
    api.pull.return_value = {
        "state": "open",
        "head": {"sha": "a" * 40},
        "base": {"ref": "master"},
    }
    error = subprocess.CalledProcessError(1, "gh")
    with patch(
        "report_review_status.subprocess.check_output",
        side_effect=[error, '{"id": 55}'],
    ) as gh, patch("report_review_status.time.sleep"):
        finish(
            api,
            42,
            1,
            9,
            "success",
            "https://example.test/review/1",
            review_event="approve",
        )
        assert gh.call_count == 2
        assert json.loads(gh.call_args.kwargs["input"])["conclusion"] == "success"


def test_lost_create_response_reuses_created_check(api, monkeypatch):
    monkeypatch.setenv("APP_ID", "42")
    record = {**request(), "comment_id": 123}
    error = subprocess.CalledProcessError(1, "gh")
    listed = json.dumps(
        {
            "check_runs": [
                {"id": 54, "app": {"id": 42}, "external_id": "9"},
                {"id": 55, "app": {"id": 42}, "external_id": "123"},
            ]
        }
    )
    with patch(
        "report_review_status.subprocess.check_output", side_effect=[error, listed]
    ) as gh, patch("report_review_status.time.sleep"):
        update(record, "queued", "Review is queued.")
    assert record["check_run_id"] == 55
    methods = [call.args[0][3] for call in gh.call_args_list]
    assert methods == ["POST", "GET"]
    assert json.loads(gh.call_args_list[0].kwargs["input"])["external_id"] == "123"


def test_recovery_keeps_app_identity(api, monkeypatch):
    monkeypatch.setenv("APP_ID", "42")
    record = {**request(), "comment_id": 123}
    runs = [
        {"id": i, "app": {"id": app}, "external_id": "123"}
        for i, app in [(54, 7), (55, 42)]
    ]

    def reply(argv, **kwargs):
        if "POST" in argv:
            raise subprocess.CalledProcessError(1, "gh")
        return json.dumps({"total_count": 2, "check_runs": runs})

    with patch("report_review_status.subprocess.check_output", side_effect=reply):
        update(record, "queued", "Review is queued.")
    assert record["check_run_id"] == 55


def test_failed_lookup_does_not_repeat_ambiguous_create(api, monkeypatch):
    monkeypatch.setenv("APP_ID", "42")
    record = {**request(), "comment_id": 123}
    error = subprocess.CalledProcessError(1, "gh")
    with patch(
        "report_review_status.subprocess.check_output",
        side_effect=[error, error, '{"id": 56}'],
    ) as gh, patch("report_review_status.time.sleep"):
        update(record, "queued", "Review is queued.")
    assert "check_run_id" not in record
    assert [call.args[0][3] for call in gh.call_args_list] == ["POST", "GET"]


def test_registration_does_not_repeat_ambiguous_create(api, monkeypatch):
    monkeypatch.setenv("APP_ID", "42")
    api.comments.return_value = []
    api.create.return_value = 9
    api.ci_run.return_value = {
        "id": 7,
        "run_attempt": 1,
        "status": "in_progress",
        "html_url": "https://github.com/openwisp/repo/actions/runs/7",
    }
    record = {**request(), "comment_id": 123}
    error = subprocess.CalledProcessError(1, "gh")
    with patch(
        "report_review_status.subprocess.check_output",
        side_effect=[error] * 3,
    ) as gh, patch("report_review_status.time.sleep"):
        ci_requests.register(api, 42, 17, record, {})
    assert [call.args[0][3] for call in gh.call_args_list] == ["POST", "GET", "GET"]
    assert record["check_run_unconfirmed"] is True


def test_unconfirmed_check_is_recovered_before_next_update(api, monkeypatch):
    monkeypatch.setenv("APP_ID", "42")
    record = {**request(), "comment_id": 123, "check_run_unconfirmed": True}
    listed = json.dumps(
        {"check_runs": [{"id": 55, "app": {"id": 42}, "external_id": "123"}]}
    )
    with patch(
        "report_review_status.subprocess.check_output",
        side_effect=[listed, '{"id": 55}'],
    ) as gh:
        update(record, "in_progress", "Review is running.")
    assert record["check_run_id"] == 55
    assert "check_run_unconfirmed" not in record
    assert [call.args[0][3] for call in gh.call_args_list] == ["GET", "PATCH"]
    assert gh.call_args.args[0][4].endswith("/check-runs/55")


def test_confirmed_absence_retries_create(api, monkeypatch):
    monkeypatch.setenv("APP_ID", "42")
    record = {**request(), "comment_id": 123}
    error = subprocess.CalledProcessError(1, "gh")
    with patch(
        "report_review_status.subprocess.check_output",
        side_effect=[error, '{"total_count": 0, "check_runs": []}', '{"id": 56}'],
    ) as gh, patch("report_review_status.time.sleep"):
        update(record, "queued", "Review is queued.")
    assert record["check_run_id"] == 56
    assert [call.args[0][3] for call in gh.call_args_list] == ["POST", "GET", "POST"]


def test_truncated_lookup_does_not_repeat_create(api, monkeypatch):
    monkeypatch.setenv("APP_ID", "42")
    record = {**request(), "comment_id": 123}
    error = subprocess.CalledProcessError(1, "gh")
    runs = [{"id": i, "app": {"id": 42}, "external_id": "9"} for i in range(100)]
    listed = json.dumps({"total_count": 101, "check_runs": runs})
    with patch(
        "report_review_status.subprocess.check_output",
        side_effect=[error, listed, '{"id": 1000}'],
    ) as gh, patch("report_review_status.time.sleep"):
        update(record, "queued", "Review is queued.")
    assert "check_run_id" not in record
    assert record["check_run_unconfirmed"] is True
    assert [call.args[0][3] for call in gh.call_args_list] == ["POST", "GET"]


def test_recovery_needs_app_id(api, monkeypatch):
    monkeypatch.delenv("APP_ID", raising=False)
    record = {**request(), "comment_id": 123}
    error = subprocess.CalledProcessError(1, "gh")
    with patch(
        "report_review_status.subprocess.check_output", side_effect=[error] * 3
    ) as gh, patch("report_review_status.time.sleep"):
        update(record, "queued", "Review is queued.")
    assert "check_run_id" not in record
    assert [call.args[0][3] for call in gh.call_args_list] == ["POST"]


def test_failed_record_save_completes_new_check(api):
    api.update.side_effect = RuntimeError("comment update failed")
    record = {**request(), "comment_id": 123}
    with patch(
        "report_review_status.subprocess.check_output", return_value='{"id": 55}'
    ) as gh:
        with pytest.raises(RuntimeError):
            save_request_comment(api, 9, record, "Checking primary CI.")
    assert [call.args[0][3] for call in gh.call_args_list] == ["POST", "PATCH"]
    assert gh.call_args.args[0][4].endswith("/check-runs/55")
    assert json.loads(gh.call_args.kwargs["input"])["conclusion"] == "neutral"


def test_failed_record_save_recovers_unconfirmed_check(api, monkeypatch):
    monkeypatch.setenv("APP_ID", "42")
    api.update.side_effect = RuntimeError("comment update failed")
    record = {**request(), "comment_id": 123}
    error = subprocess.CalledProcessError(1, "gh")
    listed = json.dumps(
        {
            "total_count": 1,
            "check_runs": [{"id": 55, "app": {"id": 42}, "external_id": "123"}],
        }
    )
    with patch(
        "report_review_status.subprocess.check_output",
        side_effect=[error, error, listed, '{"id": 55}'],
    ) as gh, patch("report_review_status.time.sleep"):
        with pytest.raises(RuntimeError):
            save_request_comment(api, 9, record, "Checking primary CI.")
    methods = [call.args[0][3] for call in gh.call_args_list]
    assert methods == ["POST", "GET", "GET", "PATCH"]
    assert gh.call_args.args[0][4].endswith("/check-runs/55")
    assert json.loads(gh.call_args.kwargs["input"])["conclusion"] == "neutral"


def test_check_titles_omit_links_and_commit(api):
    record = request()
    run = {
        "id": 7,
        "run_attempt": 1,
        "status": "in_progress",
        "html_url": "https://github.com/openwisp/repo/actions/runs/7",
    }
    api.ci_run.return_value = run
    with patch(
        "report_review_status.subprocess.check_output", return_value='{"id": 55}'
    ) as gh:
        check_ci(api, 9, record, {})
        output = json.loads(gh.call_args.kwargs["input"])["output"]
        assert output["title"] == "Waiting for CI to complete."
        assert "[CI to complete](https://github.com/" in output["summary"]
        api.run_attempt.return_value = {
            **run,
            "status": "completed",
            "conclusion": "success",
        }
        check_ci(api, 9, record, {})
        output = json.loads(gh.call_args.kwargs["input"])["output"]
        assert output["title"] == "Review is running."


def test_missing_checks_token_keeps_review_running(monkeypatch, tmp_path):
    import coordinate_review

    event = tmp_path / "event.json"
    event.write_text(json.dumps({"comment": {"id": 123}}))
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    for key, value in {
        "STAGE": "review",
        "HEAD_SHA": "a" * 40,
        "CI_ENABLED": "false",
        "REPOSITORY": "openwisp/repo",
        "PR_NUMBER": "17",
        "APP_ID": "42",
        "GITHUB_RUN_ID": "12",
        "CHECKS_TOKEN": "",
    }.items():
        monkeypatch.setenv(key, value)
    with patch(
        "report_review_status.subprocess.check_output",
        return_value='{"id": 55}',
    ) as gh:
        coordinate_review.main()
    assert not gh.called
    assert "stage=review\n" in (tmp_path / "output").read_text()


def test_finish_reports_memory_failure_in_comment_and_check(api):
    api.comment.return_value = {
        "id": 9,
        "performed_via_github_app": {"id": 42},
        "body": record_body(
            {**request(), "state": "reviewing", "check_run_id": 55}, "Running"
        ),
    }
    api.pull.return_value = {
        "state": "open",
        "head": {"sha": "a" * 40},
        "base": {"ref": "master"},
    }
    with patch(
        "report_review_status.subprocess.check_output", return_value='{"id": 55}'
    ) as gh:
        finish(
            api,
            42,
            1,
            9,
            "skipped",
            run_url="https://github.com/run/1",
            memory_limit_exceeded=True,
        )
    message = "exceeded its memory limit. Request another review."
    assert message in api.update.call_args.args[1]
    payload = json.loads(gh.call_args.kwargs["input"])
    assert message in payload["output"]["summary"]
    assert payload["output"]["title"] == "AI review exceeded its memory limit."
    assert payload["conclusion"] == "neutral"


def test_workflow_passes_memory_failure_to_both_completion_jobs():
    workflow = SCRIPTS.parents[2] / "workflows" / "reusable-bot-ai-review.yml"
    jobs = yaml.safe_load(workflow.read_text())["jobs"]
    review = jobs["review"]
    run = next(step for step in review["steps"] if step["name"] == "Run review")
    assert review["outputs"]["memory_limit_exceeded"] == (
        f"${{{{ steps.{run['id']}.outputs.memory_limit_exceeded }}}}"
    )
    for job, step in (
        ("finish-ci-request", "Finish request"),
        ("finish-review-check", "Complete check from published verdict"),
    ):
        completion = next(
            item for item in jobs[job]["steps"] if item.get("name") == step
        )
        assert completion["env"]["MEMORY_LIMIT_EXCEEDED"] == (
            "${{ needs.review.outputs.memory_limit_exceeded }}"
        )
