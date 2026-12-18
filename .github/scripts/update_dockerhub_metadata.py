#!/usr/bin/env python3
"""Update Docker Hub repository description, overview and categories.

Runs from GitHub Actions on release tags, using the existing
DOCKERHUB_USERNAME and DOCKERHUB_TOKEN secrets. The token needs the
repo:admin scope to edit repository metadata.

A new service repository appears in Docker Hub only after the images workflow
pushes its first image. The script therefore waits for missing repositories
instead of failing the metadata run that starts beside the image builds.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[2]
METADATA_PATH = ROOT / ".github" / "dockerhub-metadata.json"
API = "https://hub.docker.com/v2"
WAIT_SECONDS = 3600
POLL_SECONDS = 30


def auth_token(username: str, token: str) -> str:
    response = requests.post(
        f"{API}/auth/token",
        json={"identifier": username, "secret": token},
        timeout=30,
    )
    response.raise_for_status()
    access_token = response.json().get("access_token")
    if not access_token:
        raise RuntimeError("Docker Hub did not return an access_token")
    return str(access_token)


def repository_exists(namespace: str, repository: str, headers: dict[str, str]) -> bool:
    response = requests.get(
        f"{API}/repositories/{namespace}/{repository}/",
        headers=headers,
        timeout=30,
    )
    if response.status_code == 404:
        return False
    response.raise_for_status()
    return True


def update_repository(namespace: str, repository: str, metadata: dict, headers: dict[str, str]) -> None:
    description = metadata["description"]
    full_description = metadata["full_description"]
    categories = metadata["categories"]

    response = requests.patch(
        f"{API}/namespaces/{namespace}/repositories/{repository}",
        headers=headers,
        json={"description": description, "full_description": full_description},
        timeout=30,
    )
    response.raise_for_status()

    response = requests.patch(
        f"{API}/repositories/{namespace}/{repository}/categories/",
        headers=headers,
        json=categories,
        timeout=30,
    )
    response.raise_for_status()

    verify = requests.get(f"{API}/repositories/{namespace}/{repository}/", timeout=30)
    verify.raise_for_status()
    current = verify.json()
    if current.get("description") != description:
        raise RuntimeError(f"{repository}: description did not stick")
    if (current.get("full_description") or "") != full_description:
        raise RuntimeError(f"{repository}: overview did not stick")
    got = {item["slug"] for item in current.get("categories", [])}
    want = {item["slug"] for item in categories}
    if not want.issubset(got):
        raise RuntimeError(f"{repository}: categories {sorted(got)} do not include {sorted(want)}")


def main() -> int:
    username = os.environ.get("DOCKERHUB_USERNAME", "").strip()
    token = os.environ.get("DOCKERHUB_TOKEN", "").strip()
    if not username or not token:
        print("DOCKERHUB_USERNAME and DOCKERHUB_TOKEN are required", file=sys.stderr)
        return 1

    metadata = json.loads(METADATA_PATH.read_text(encoding="utf-8"))
    repositories = metadata.get("repositories", {})
    if not repositories:
        print("No repositories in metadata file", file=sys.stderr)
        return 1

    access_token = auth_token(username, token)
    headers = {"Authorization": f"Bearer {access_token}"}
    pending = dict(repositories)
    deadline = time.monotonic() + WAIT_SECONDS
    while pending:
        for repository in list(pending):
            if not repository_exists(username, repository, headers):
                continue
            update_repository(username, repository, pending.pop(repository), headers)
            print(f"updated {username}/{repository}", flush=True)
        if not pending:
            break
        if time.monotonic() >= deadline:
            print(f"timed out waiting for Docker Hub repositories: {', '.join(pending)}", file=sys.stderr)
            return 1
        print(f"waiting for Docker Hub repositories: {', '.join(pending)}", flush=True)
        time.sleep(POLL_SECONDS)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
