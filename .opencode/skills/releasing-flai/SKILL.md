---
name: releasing-flai
description: "Use when publishing a prepared FLAI release (vX.Y) — after the release gate passes and the user asks to commit/push, merge master, mirror to GitHub, wait for CI, or publish release images."
---

# Releasing FLAI

Preparation (`preparing-flai-release`) ends at a green local gate. This skill ships that tree; it never repeats the gate or changes scope.

## Hard rules

- Only touch remotes and hosts named in the current request. `origin` (Gitea) is authoritative; `github` is an explicit mirror.
- Never commit directly to `master`. It advances only by `git merge --no-ff vX.Y` from the release branch.
- Fix CI failures on Gitea `vX.Y`, then repeat the whole sync cycle. Never edit the GitHub mirror directly.
- Never force-push or rebase a shared branch.
- Do not create or push a release tag unless the user asked for a tag (or explicitly approved one to publish images). Never tag before GitHub CI is green.
- Never print secrets. Image publication uses GitHub Secrets `DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN`.

## 1. Commit and push the release branch (Gitea)

```bash
git status --short && git branch --show-current   # must be vX.Y
# commit release changes in logical commits with English messages; .githooks checks them
git push origin vX.Y
```

## 2. Promote to master (Gitea)

```bash
git checkout master && git pull --ff-only origin master
git merge --no-ff vX.Y -m "Merge vX.Y release into master"
git push origin master
git checkout vX.Y
```

## 3. Mirror to GitHub

```bash
git push github vX.Y:vX.Y
git push github master:main
git ls-remote --heads github vX.Y main   # SHAs must match local
```

## 4. Wait for CI and fix loop

The CI workflow runs on GitHub `main`/`master`/`dev`, not on a plain `vX.Y` push.

```bash
gh run list --branch main --limit 5 \
  --json databaseId,workflowName,headSha,status,conclusion,url
gh run watch <run-id> --exit-status
gh run view <run-id> --log-failed   # inspect FAILED lines and short test summary
```

If CI fails, fix on Gitea `vX.Y`, commit and `git push origin vX.Y`, repeat steps 2–3, and wait for the new run. Do not proceed to tagging while CI is red. Do not run the full local suite while waiting; CI is the merge gate and the local RAM policy forbids heavy runs.

## 5. Tag and publish images

Only after green CI and when a tag is authorised:

```bash
git tag -a vX.Y -m "FLAI vX.Y" master
git push origin vX.Y
git push github vX.Y
```

The `vX.Y` tag triggers `.github/workflows/images.yml` (GHCR and Docker Hub) and `.github/workflows/dockerhub-metadata.yml`. If images must be published without a tag, use `workflow_dispatch` for both workflows or ask the user about the tag first.

Wait for both workflows:

```bash
gh run list --workflow images.yml --limit 5 --json databaseId,status,conclusion,url
gh run list --workflow dockerhub-metadata.yml --limit 5 --json databaseId,status,conclusion,url
gh run watch <run-id> --exit-status
```

## 6. Verify and report

```bash
docker manifest inspect ghcr.io/barval/flai-web:<version>
docker manifest inspect docker.io/barval/flai-web:<version>
```

Verify every matrix image built by `images.yml`, confirm Docker Hub metadata succeeded, and report the exact Gitea/GitHub SHAs, tag, CI run URLs/conclusions, image checks, and anything blocked (for example missing Docker Hub secrets).
