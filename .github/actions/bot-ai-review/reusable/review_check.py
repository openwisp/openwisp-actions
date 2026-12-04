"""Report review progress using the workflow token, separate from the Companion app."""

import json
import os
import subprocess
import sys
import time

ATTEMPTS = 3
RETRY_DELAY = 5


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
    # The model and Companion app never receive this write-scoped workflow token.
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
