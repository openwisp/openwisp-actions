"""Verify the reviewer sandbox and model variant (e.g. high or max) before the review."""

import json
import os
import secrets
import subprocess
import sys
from pathlib import Path


def main():
    config, model, effort = sys.argv[1:]
    expected = json.loads(Path(config).read_text())
    # Keep one private server for the checks. Each standalone API call would
    # otherwise start with empty catalogs, even for an installed provider.
    os.environ["OPENCODE_PASSWORD"] = secrets.token_hex(32)
    with subprocess.Popen(
        ["opencode", "serve", "--stdio", "--hostname", "127.0.0.1", "--port", "0"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as server:
        url = json.loads(server.stdout.readline())["url"]
        # Unlike the raw API, the models command waits for provider discovery.
        subprocess.run(
            ["opencode", "models", "--server", url],
            stdout=subprocess.DEVNULL,
            check=True,
        )
        documents = [
            item["info"]
            for item in query(url, "config.get")
            if item["type"] == "document"
        ]
        if len(documents) != 1 or any(
            documents[0].get(key) != expected[key]
            for key in ("shell", "permissions", "policies")
        ):
            sys.exit(
                "::error::OpenCode did not load the expected sandbox configuration"
            )
        if query(url, "skill.list")["data"] != []:
            sys.exit("::error::OpenCode skills must be disabled")
        if effort:
            for item in query(url, "model.list")["data"]:
                if f"{item['providerID']}/{item['id']}" != model:
                    continue
                if any(variant["id"] == effort for variant in item.get("variants", [])):
                    return
                break
            sys.exit(f"::error::Effort {effort!r} is not available for {model}")


def query(url, operation):
    return json.loads(
        subprocess.check_output(
            [
                "opencode",
                "api",
                operation,
                "--server",
                url,
                "--param",
                f"location[directory]={os.getcwd()}",
            ]
        )
    )


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, subprocess.CalledProcessError):
        sys.exit("::error::Could not verify OpenCode configuration or model catalog")
