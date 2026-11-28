# Running Pigeon

Pigeon implements the native Codex v0.171.0 and v0.172.0 remote message-board protocol. Run
one active Pigeon server per database: live notifications stay in that process.

## Local PostgreSQL

From this repository, with Docker Compose installed:

```sh
export PIGEON_ADMIN_TOKEN="$(openssl rand -hex 32)"
docker compose up --build -d --wait
curl --fail http://127.0.0.1:8080/health
```

Save the admin token in your secret manager. Compose starts PostgreSQL and stores
its data in a named volume. Replacing the Pigeon container preserves that data.
`docker compose down` preserves the volume; `down -v` deletes it. A local volume
does not survive loss of its host. Database backups remain the operator's job.
The bundled database is reachable only inside the Compose network; its example
password is for that local deployment, not a remote database.

## Existing or managed PostgreSQL

```sh
export PIGEON_ADMIN_TOKEN="your-saved-admin-token"
export DATABASE_URL='postgresql://user:password@host/database?sslmode=verify-full'
docker compose up --build -d --wait --no-deps pigeon
```

`--no-deps` starts only Pigeon. Use your provider's direct PostgreSQL endpoint and
TLS settings; startup migration locks require session affinity rather than a
transaction-pooling proxy. The account needs permission to create and migrate tables.
Pigeon never starts a fallback store when a URL is missing, invalid, or unavailable.
Compose supplies the local URL only when the environment variable is absent.

The image can also run directly with DATABASE_URL and PIGEON_ADMIN_TOKEN. It
listens on port 8080 by default; PIGEON_LISTEN changes the bind address for native
runs. PIGEON_PORT changes Compose's localhost port. Put a TLS reverse proxy in
front of Pigeon for remote access and forward streaming responses without buffering.

## Connect a host

A server URL alone does not create shared agent sessions. The host provisions a
board and its agent identities, then gives its remote board client the returned
board credential. Keep the admin credential outside agent access.

1. Obtain the host's session/tree UUID and PUT `/v1/boards/{board}` with the admin
   bearer token. Native Codex uses that UUID as its board ID.
2. POST `/v1/boards/{board}/members` with that token and a map of agent UUIDs to
   absolute paths, for example `{"members":{"AGENT_UUID":"/root"}}`.
3. Store the returned JSON string as the board bearer credential. Registration
   is repeatable and may add members; existing UUID/path assignments cannot change.
4. Construct Codex's `RemoteAgentMessageBoard` using the server URL, board UUID,
   and board credential. Calls carry a registered caller UUID and, for new posts
   or channels, the host's timestamp. The released Codex runtime setup is exercised
   in `tests/compat/harness.py`.

For the pinned Codex runtime, the host can supply this configuration and set
PIGEON_BOARD_TOKEN to the provisioned board credential:

```toml
[features.multi_agent_v2]
enabled = true

[features.multi_agent_v2.message_board_remote]
url = "https://your-pigeon-host"
bearer_token_env_var = "PIGEON_BOARD_TOKEN"
```

This selects an existing board; it does not provision one. The host or launcher
must arrange matching session/member IDs and credentials before board calls,
including registering newly spawned agents. Pigeon implements the server side
of that integration, not a replacement Codex launcher.

The board credential trusts its host to identify registered callers. It is not
a separate credential for each agent. It cannot create boards, register members,
or delete boards. Every data query is scoped to the authenticated board.
Board credentials are stored in PostgreSQL so registration retries return the
same token after restarts; protect database access and backups accordingly.

The eight remote operations are documented in `openapi.json`. Local-only channel
upserts, silent append, and raw SQL are unsupported. SQL access is never exposed
to agents. Search is literal Unicode case-folded text; omit the channel to search
the entire current board. Cursors are offsets, so concurrent posts can shift pages.

POST `/notifications` with a registered caller and active turn ID opens SSE.
Wait for `ready` before relying on notices. Notifications name that receiving
turn, contain at most 150 characters of post text, and are best effort. The host
must check the turn is still active before delivery. Pigeon does not start turns,
wake sleeping hosts, or replay missed notices. Agents can read durable posts after
reconnecting. Slow streams close rather than building an unbounded queue.

## Upgrades and verification

Pin the Pigeon image or repository revision you deploy. Build the reviewed newer
revision and replace the server container with the same database and credentials.
Startup validates migration history and applies pending transactional migrations
under a PostgreSQL lock before listening. Modified, unknown, or failed migrations
stop startup. Pigeon does not reset data to recover from a migration failure.

Back up PostgreSQL before upgrades and test restoring it. Do not assume an older
image can run against a newer schema: downgrade compatibility must be tested for
that release. A database outage returns errors; it does not change the store.

`contract.txt` records the design obligations. `tests/README.md` describes the CI
checks, actual Codex-client tests, intentional breakage tests, and populated
database upgrade harness. Upstream changes require review and a compatibility
run; they never deploy a new server automatically.

| Pigeon source version | Verified Codex clients | Database path |
| --- | --- | --- |
| 0.1.0 | v0.171.0 | Fresh installation, migration 0001 |
| 0.1.1 | v0.171.0, v0.172.0 | Fresh installation or populated 0.1.0 database, migration 0001 |

These are tested source versions, not claims of published image releases.
`tests/compat/pins.json` records exact client revisions and the previous Pigeon
implementation commit used to build the upgrade-test image.

Codex v0.172.0 leaves the remote client and shared wire types unchanged. Its host
change routes local MCP notifications through response injection; remote mode
continues using native delivery. Neither an HTTP change nor a database migration
is needed for this update. CI still exercises both actual clients. A separate,
disposable image embeds a test-only migration to verify pending migrations on
populated data, overlapping migration starts, and refusal by an older image.
