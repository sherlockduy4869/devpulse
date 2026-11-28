"""Smoke test: check that the Jira and GitHub credentials in the environment work.

Usage (after loading .env with `set -a && source .env && set +a`):
    python scripts/smoke_api.py
"""

import logging
import os

from requests.auth import HTTPBasicAuth

from devpulse.common.http import HttpClient

GITHUB_API_VERSION = "2026-03-10"


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )

    jira = HttpClient(
        base_url=os.environ["JIRA_BASE_URL"],
        headers={"Accept": "application/json"},
        auth=HTTPBasicAuth(os.environ["JIRA_EMAIL"], os.environ["JIRA_API_TOKEN"]),
    )
    me = jira.get_json("/rest/api/3/myself")
    print(f"Jira OK   -> {me['displayName']}")

    github = HttpClient(
        base_url="https://api.github.com",
        headers={
            "Authorization": f"Bearer {os.environ['GH_API_TOKEN']}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": GITHUB_API_VERSION,
        },
    )
    core = github.get_json("/rate_limit")["resources"]["core"]
    print(f"GitHub OK -> {core['remaining']}/{core['limit']} requests left this hour")


if __name__ == "__main__":
    main()
