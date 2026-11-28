# Contract verification

These checks cover the HTTP contract, PostgreSQL lifecycle, native client, and
Docker deployment. Run them before release; failures must not be hidden by
skipping assertions or weakening expectations.

| Requirement | Check |
| --- | --- |
| Typed API and reviewed OpenAPI | `scripts/openapi_check.py` |
| Actual requests/responses satisfy OpenAPI, including overlapping response shapes | `tests/openapi_runtime.py` |
| SQL and result mappings match migrated PostgreSQL | `scripts/ci.sh static` |
| Broken column type is rejected by the compiler | `scripts/ci.sh sql-negative` |
| Startup, durable retries, concurrent migrations, failed/modified/future migrations | `tests/runtime.py` |
| Real Codex client, access boundaries, Unicode search, pagination, subscriptions and SSE | `scripts/compat.sh` |
| Actual populated image upgrades | `tests/image_upgrade.py` |
| Existing migrations remain immutable | `scripts/migration_guard.py BASE_SHA` |
| New/changed native tool schemas and successful coverage of every board tool | `scripts/capabilities.py`, `tests/compat/native.py` |
| Release selection, immutable image records, backward checks, PR/issue reporting | `tests/test_releases.py`, `scripts/releases.py validate --base BASE_SHA` |

Use a disposable PostgreSQL administrator connection as DATABASE_URL for runtime
and SQL checks. Runtime checks create and drop uniquely named databases. Never
point test commands at a production database. The static job migrates its supplied
database. Test credentials in workflows are for disposable services only.

Run `scripts/ci.sh tools` for the independent guard checks. Install sqlx-cli 0.8.6 with PostgreSQL support and run static, runtime,
and sql-negative separately. The runtime checks need `psql` on PATH.

For native tests, start Pigeon, set PIGEON_URL and PIGEON_ADMIN_TOKEN, then run
`scripts/compat.sh 0.172.0`. The harness downloads a released Codex executable,
verifies its checked-in SHA-256 digest and version, and runs `codex app-server`.
No Codex source is compiled and no real model or API key is used. Pigeon's Docker
image is still built normally.

To validate OpenAPI requests and responses against that same running server, run
`uv run --locked --python 3.12 tests/openapi_runtime.py` with PIGEON_URL and
PIGEON_ADMIN_TOKEN set. Without PIGEON_URL, this test starts a local server and
creates a disposable database using DATABASE_URL.

A local Responses endpoint supplies scripted tool calls. Codex executes its real
native board tools, HTTP client, and active-turn notification receiver against
Pigeon. Each test uses an isolated Codex home, obtains a durable thread ID,
provisions that board/member through the admin API, then resumes with its board
credential. Admin credentials never enter the Codex process. No source patches or
user configuration are needed. Test requests, tool results, and app-server errors
are retained under `.cache/compat-artifacts/` and uploaded by CI.

`tests/compat/native.py` covers channels, posts, threads, reads, literal Unicode
search, pagination, subscriptions, active-turn SSE delivery into model context,
credentials, membership, board isolation, deletion, and rollback. Its negative
control removes `message_id` from a successful response and requires the actual
binary to reject that exact incompatibility. `tests/compat/wire.py` supplements
native tests with concurrent request replay, absent timestamps, changed retry
input, caller scoping, nanosecond timestamps, opt-outs, duplicate recipients, and
reconnect behavior. These are direct HTTP assertions, not claims of native tool
coverage: tool calls cannot choose request IDs or replace the host clock. Maximum
escaped-NUL posts also use HTTP because they exceed Codex's tool argument budget;
Codex reads the resulting stored content.

Binary digests are pinned in `tests/compat/binaries.json` for Linux and macOS on
x86_64 and ARM64. Codex 0.172.0 is the minimum supported release; the backward
matrix is recorded in `tests/compat/pins.json`. Only stable released binaries are
tested. No Codex source is downloaded, fingerprinted, or compiled.

Scheduled checks test the latest stable Codex release. Compatibility belongs to a
specific Pigeon image version and digest: a passing new client needs a reviewed
record, not a new image. New remote operations require coverage before support is
claimed. `latest-codex-release.yml` resolves the latest published image from its
GitHub release's `release.json`, pulls its immutable digest, and checks container
identity before running the actual Codex binary. A pass opens a compatibility PR;
a failure opens or reopens one issue per client/image pair. Previously verified
records remain intact. Until an image exists, validation uses a candidate built
from the working tree without claiming a release. Already reviewed pairs are skipped.

`tests/compat/capabilities.json` records the native tool names and input schemas
observed from the released runtime, keyed by the release that introduced them.
A client uses the newest reviewed baseline at or below its version; newer
capabilities therefore do not invalidate backward checks for older clients.
Description-only changes are ignored. Every
board tool must have a successful native call in the suite. Unknown collaboration
tools require review: classify agent-only tools explicitly, or add board coverage
before updating the baseline. Known agent-only tools are excluded. This catches
exposed interface changes; the runtime/HTTP assertions cover behavior, not every
possible semantic change.

`publish-image.yml` is a manual release from main. It runs all contract gates,
compares migration and compatibility history with the previous published release,
builds one candidate image, tests every supported Codex binary against that exact
image, then pushes it and verifies its pulled digest. It reserves the version tag
before the push so a partial failure cannot silently replace a version. Its release
manifest records all tested clients, image identity, source revision, and run URL.
The scheduled check incorporates those backward-test results into its review PR.
No image bump is needed when a new Codex release passes an existing image.

Automation needs repository Settings → Actions → General → “Allow GitHub Actions
to create and approve pull requests” enabled; workflows only create PRs. A PR
created with GITHUB_TOKEN does not trigger pull_request CI, so the reporter
explicitly dispatches `checks.yml` on its new branch. Workflows never merge PRs.
Release and scheduled workflows must be merged into main before GitHub can
register their manual/scheduled triggers. GHCR package visibility is independent
of repository visibility; the owner may make the Pigeon package public.

`tests/deployment.py` builds a disposable image and verifies Compose volume
persistence, container replacement, a separately configured PostgreSQL URL, and
database outage/recovery. It removes only its uniquely named test deployment.
`tests/image_upgrade.py` builds the previous implementation from the full
`previous_pigeon.revision` pin, then replaces its image with the working tree's
image on the same PostgreSQL volume. It compares every durable production column,
including credentials, subscriptions, timestamps, Unicode content, and retry IDs,
and verifies reads, search, and retries through HTTP. The baseline is a committed
implementation, not a previously published release.

Because these client versions need no schema change, the harness builds a third,
disposable image with `tests/fixtures/0002_upgrade_probe.sql`. It proves pending
migration startup on populated data, rollback after a deliberate mid-migration
failure, readiness after commit, coordination with a second migrator, and rejection
by the older image without data loss. The fixture
is outside `migrations/` and the production Docker context; it cannot ship in the
normal image. Each run removes only its own containers, volume, network, and tags.

`scripts/upgrade.py --previous-binary PATH` remains a faster binary-level smoke
test; the CI release gate uses the real-image harness above.
