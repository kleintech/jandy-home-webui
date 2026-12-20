# Contributing

Thanks for helping. The most useful thing right now is hearing how it does on pools other
than the author's: see "Tested on" in the [README](README.md#tested-on), and
[open an issue](https://github.com/kleintech/jandy-home-webui/issues/new/choose) with what
you found.

## Running it locally

Needs Python 3.14 and [uv](https://docs.astral.sh/uv/). No pool needed: the mock backend
runs a pretend one.

```bash
uv sync
uv run pytest
JANDY_BACKEND=mock MOCK_POOL=combo OWNER_PIN=123456 CONFIG_PATH=/tmp/pool.json \
  uv run uvicorn app.main:app --reload --port 8080
```

`MOCK_POOL` picks the pretend pool: `full`, `combo`, `pool_only` or `heat_pump`. The
README's [Development](README.md#development) section says where things are.

## Pull requests

- **Keep the house rules on the server.** Limits and "you can't do that right now" checks
  belong in `app/service.py`, not only in the page.
- **Every test names the bug it would catch**, in a comment (see the existing tests). A
  test that can't fail for a real reason isn't wanted.
- **Never send a command to a real pool from a test.** `tests/test_iaqualink_backend.py`
  shows how to run the real library against a fake iAqualink cloud.
- **No new runtime dependencies or CDNs** in the page without a good reason: it's plain
  HTML, CSS and JS with no build step.
- **Update README.md** when behavior or a setting changes, and add a line under
  `## [Unreleased]` in [CHANGELOG.md](CHANGELOG.md).
- CI runs `uv run pytest` on every pull request.

## Your pool's details

`python -m app.discover` (or `docker compose run --rm pool python -m app.discover`) lists
what the panel reports and prints only the last 4 characters of the serial. Before you
paste anything else from your setup into an issue, remove your iAqualink email, password,
serial, owner PIN and owner secret.

## Releasing (maintainer)

1. In one pull request: set the version in `pyproject.toml` and `newTag` in
   `k8s/kustomization.yaml`, run `uv lock`, and rename `## [Unreleased]` in `CHANGELOG.md`
   to `## [X.Y.Z] - YYYY-MM-DD` (with a new empty `## [Unreleased]` above it). Merge it.
2. Tag the merge commit and push the tag: `git tag vX.Y.Z <commit> && git push origin vX.Y.Z`.
3. `.github/workflows/release.yaml` checks that the tag, `pyproject.toml`, `k8s/` and the
   changelog agree, runs the tests, pushes `ghcr.io/kleintech/jandy-home-webui:X.Y.Z`
   (and `X.Y`, `X`, `latest`) for amd64 and arm64, and creates the GitHub release from the
   changelog section. Before that last step it checks the image can be pulled without
   logging in. **On the first release** GitHub may create the package as private, and that
   check fails: open the package (the repository's Packages link) → Package settings →
   Change visibility → Public, then re-run the failed job.

Versions follow [semantic versioning](https://semver.org): a major version for anything that
makes people change their setup (a removed setting, a changed saved-settings format that
can't be read back), a minor one for new features, a patch for fixes. The HTTP API isn't
covered: it's for the page, and can change in any release.
