# Contract verification

The checks are introduced before the server. Missing Cargo, migration, OpenAPI,
and Docker artifacts are expected failures until the implementation PR lands.
Tests must then pass without removing assertions or weakening expectations.

| Requirement | Check |
| --- | --- |
| Typed API and reviewed OpenAPI | `scripts/openapi_check.py` |
| Actual requests/responses satisfy OpenAPI, including overlapping response shapes | `tests/openapi_runtime.py` |
| SQL and result mappings match migrated PostgreSQL | `scripts/ci.sh static` |
| Broken column type is rejected by the compiler | `scripts/ci.sh sql-negative` |
| Startup, durable retries, concurrent migrations, failed/modified/future migrations | `tests/runtime.py` |
| Real Codex client, access boundaries, Unicode search, pagination, subscriptions and SSE | `scripts/compat.sh` |
| Existing migrations remain immutable | `scripts/migration_guard.py BASE_SHA` |
| Changes to upstream client, types, or host | `scripts/upstream.py drift` |

Use a disposable PostgreSQL administrator connection as DATABASE_URL for runtime
and SQL checks. Runtime checks create and drop uniquely named databases. Never
point test commands at a production database. The static job migrates its supplied
database. Test credentials in workflows are for disposable services only.

Run `scripts/ci.sh tools` for the independent guard checks. Once implementation
exists, install sqlx-cli 0.8.6 with PostgreSQL support and run static, runtime,
and sql-negative separately. The runtime checks need `psql` on PATH.

For native tests, start Pigeon, set PIGEON_URL and PIGEON_ADMIN_TOKEN, then run
`scripts/compat.sh 0.171.0`. The harness downloads a released Codex executable,
verifies its checked-in SHA-256 digest and version, and runs `codex app-server`.
No Codex source is compiled and no real model or API key is used. Pigeon's Docker
image is still built normally.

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
x86_64 and ARM64. The scheduled check resolves the latest stable release, compares
its source fingerprints and runs its published binary using GitHub's asset digest.
Candidate checks never modify reviewed pins or claim compatibility automatically.
Unreleased `main` commits are not checked. Source archives are used only for drift
fingerprints; no Cargo workspace preparation or Codex dependency/build cache remains.

Pins are full commit SHAs in `tests/compat/pins.json`. Source fingerprints describe
reviewed remote-related files; a changed fingerprint demands review, not an
automatic production update. v0.171.0 and v0.172.0 have identical remote-client
sources. Their local-only board differences do not require an HTTP change.

The compatibility layer will add v0.172.0 to the release test matrix and exercise
replacement of the previous Pigeon image with a populated database. There is no
previous Pigeon release to claim migration compatibility with yet.

`tests/deployment.py` builds a disposable image and verifies Compose volume
persistence, container replacement, a separately configured PostgreSQL URL, and
database outage/recovery. It removes only its uniquely named test deployment.
`scripts/upgrade.py --previous-binary PATH` checks a populated database across two
actual server builds, including migration history, subscriptions, and retry IDs.
The upgrade PR supplies the previous implementation revision to this harness.
