"""Report review progress with an app token limited to checks."""

import json
import os
import subprocess
import sys
import time

ATTEMPTS = 3
RETRY_DELAY = 5
ERRORS = (subprocess.CalledProcessError, ValueError, KeyError)


def created_check(request, env):
    """Find a check whose creation succeeded although its response was lost.

    Return None only when no such check exists; raise when that is unknown.
    """
    app_id = os.environ["APP_ID"]
    result = subprocess.check_output(
        [
            "gh",
            "api",
            "--method",
            "GET",
            f"repos/{os.environ['REPOSITORY']}/commits/{request['head_sha']}/check-runs",
            "-f",
            f"check_name=AI {request['stage']}",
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
    external_id = str(request["comment_id"])
    for run in json.loads(result)["check_runs"]:
        app = run.get("app") or {}
        if str(app.get("id")) == app_id and run.get("external_id") == external_id:
            return run["id"]
    return None


def warn(error):
    # The check only mirrors progress, so callers must still save the
    # request state.
    print(f"::warning::Could not update the review check: {error}", file=sys.stderr)


def update(request, status, summary, url="", event=""):
    # The model never receives this token.
    env = {**os.environ, "GH_TOKEN": os.environ["CHECKS_TOKEN"]}
    if request.get("check_unconfirmed") and not request.get("check_id"):
        try:
            found = created_check(request, env)
        except ERRORS as error:
            warn(error)
            return
        del request["check_unconfirmed"]
        if found:
            request["check_id"] = found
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
        except ERRORS as error:
            failure = error
            if payload.get("external_id"):
                try:
                    found = created_check(request, env)
                except ERRORS as lookup_error:
                    failure = lookup_error
                    request["check_unconfirmed"] = True
                    break
                if found:
                    request["check_id"] = found
                    return
            if attempt + 1 < ATTEMPTS:
                time.sleep(RETRY_DELAY)
    warn(failure)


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
