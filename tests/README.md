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
`scripts/compat.sh 0.171.0`. This downloads the pinned upstream source, adds our
integration test to its client crate, and runs the actual client with upstream's
Cargo.lock. Release tags leave path-package version labels at 0.0.0; preparation
aligns only those labels with their manifests so `--locked` works. Source code,
registry/git dependency versions and checksums remain unchanged.
The upstream build is substantial, so CI caches its dependencies and output.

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
`scripts/protocol_negative.py` removes a required response field through a test
proxy and requires the actual client to reject that specific incompatibility.
