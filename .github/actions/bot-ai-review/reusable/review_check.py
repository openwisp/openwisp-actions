"""Report review progress with an app token limited to checks."""

import json
import os
import subprocess
import sys
import time

ATTEMPTS = 3
RETRY_DELAY = 5


def created_check(payload, env):
    """Find a check whose creation succeeded although its response was lost."""
    app_id = os.environ.get("APP_ID")
    if not app_id:
        return None
    try:
        result = subprocess.check_output(
            [
                "gh",
                "api",
                "--method",
                "GET",
                f"repos/{os.environ['REPOSITORY']}/commits/{payload['head_sha']}/check-runs",
                "-f",
                f"check_name={payload['name']}",
                "-f",
                f"app_id={app_id}",
                "-f",
                "filter=all",
                "-f",
                "per_page=100",
            ],
            text=True,
            env=env,
        )
        runs = json.loads(result)["check_runs"]
    except (subprocess.CalledProcessError, ValueError, KeyError):
        return None
    for run in runs:
        if (
            str((run.get("app") or {}).get("id")) == app_id
            and run.get("external_id") == payload["external_id"]
        ):
            return run["id"]
    return None


def update(request, status, summary, url="", event=""):
    title = summary.splitlines()[0]
    if status == "completed":
        title = {
            "approve": "Review approved.",
            "request-changes": "Review requested changes.",
            "comment": "Comment-only review; no approval.",
        }.get(event, "Review did not complete; no approval.")
    payload = {
        "status": status,
        "output": {"title": title, "summary": summary},
    }
    if url:
        payload["details_url"] = url
    if status == "completed":
        payload["conclusion"] = {
            "approve": "success",
            "request-changes": "failure",
        }.get(event, "neutral")
    endpoint = f"repos/{os.environ['REPOSITORY']}/check-runs"
    check_id = request.get("check_id")
    if check_id:
        endpoint += f"/{int(check_id)}"
    else:
        payload.update(name=f"AI {request['stage']}", head_sha=request["head_sha"])
        if request.get("comment_id"):
            payload["external_id"] = str(request["comment_id"])
    # The model never receives this token.
    env = {**os.environ, "GH_TOKEN": os.environ["CHECKS_TOKEN"]}
    # Retry transient errors, as nothing retries the final update later.
    for attempt in range(ATTEMPTS):
        try:
            result = subprocess.check_output(
                [
                    "gh",
                    "api",
                    "--method",
                    "PATCH" if check_id else "POST",
                    endpoint,
                    "--input",
                    "-",
                ],
                input=json.dumps(payload),
                text=True,
                env=env,
            )
            request["check_id"] = json.loads(result)["id"]
            return
        except (subprocess.CalledProcessError, ValueError, KeyError) as error:
            if payload.get("external_id"):
                found = created_check(payload, env)
                if found:
                    request["check_id"] = found
                    return
            if attempt + 1 < ATTEMPTS:
                time.sleep(RETRY_DELAY)
                continue
            # The check only mirrors progress, so callers must still save the
            # request state.
            print(
                f"::warning::Could not update the review check: {error}",
                file=sys.stderr,
            )


def main():
    # No check exists when creating it failed earlier.
    if not os.environ.get("CHECK_ID"):
        return
    request = {"check_id": os.environ["CHECK_ID"]}
    status = os.environ["CHECK_STATUS"]
    event = os.environ.get("REVIEW_EVENT", "")
    url = os.environ.get("REVIEW_URL") or os.environ["RUN_URL"]
    summary = "Review is running."
    if status == "completed":
        summary = f"See the [review or workflow run]({url}) for details."
    update(request, status, summary, url, event)


if __name__ == "__main__":
    main()
