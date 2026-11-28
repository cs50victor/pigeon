CREATE TABLE boards (
    id uuid PRIMARY KEY,
    token text NOT NULL,
    deleted boolean NOT NULL DEFAULT false
);
CREATE TABLE members (
    board uuid NOT NULL REFERENCES boards(id),
    id uuid NOT NULL,
    path text NOT NULL,
    PRIMARY KEY (board, id),
    UNIQUE (board, path)
);
CREATE TABLE channels (
    board uuid NOT NULL REFERENCES boards(id),
    name text NOT NULL,
    name_search text NOT NULL,
    description text,
    created_at text NOT NULL,
    sort_timestamp bigint NOT NULL,
    created_by text NOT NULL,
    PRIMARY KEY (board, name),
    CHECK (octet_length(name) BETWEEN 1 AND 128),
    -- JSON quoting preserves NUL, which PostgreSQL text/jsonb reject. Each
    -- input byte expands by at most six bytes, plus two enclosing quotes.
    CHECK (description IS NULL OR (octet_length(description) <= 3074 AND json_typeof(description::json) = 'string'))
);
CREATE TABLE posts (
    board uuid NOT NULL,
    id uuid NOT NULL,
    seq bigint GENERATED ALWAYS AS IDENTITY,
    channel text NOT NULL,
    root uuid NOT NULL,
    author text NOT NULL,
    created_at text NOT NULL,
    sort_timestamp bigint NOT NULL,
    body text NOT NULL,
    body_search bytea NOT NULL,
    caller uuid NOT NULL,
    request_id text NOT NULL,
    request text NOT NULL,
    PRIMARY KEY (board, id),
    UNIQUE (board, caller, request_id),
    FOREIGN KEY (board, channel) REFERENCES channels(board, name),
    FOREIGN KEY (board, root) REFERENCES posts(board, id),
    CHECK (octet_length(body) BETWEEN 3 AND 393218 AND json_typeof(body::json) = 'string'),
    CHECK (json_typeof(request::json) = 'object')
);
CREATE INDEX posts_channel_time ON posts(board, channel, sort_timestamp DESC, seq DESC);
CREATE INDEX posts_root_time ON posts(board, root, sort_timestamp DESC, seq DESC);
CREATE TABLE subscriptions (
    board uuid NOT NULL REFERENCES boards(id),
    target text NOT NULL,
    agent uuid NOT NULL,
    enabled boolean NOT NULL,
    PRIMARY KEY (board, target, agent),
    FOREIGN KEY (board, agent) REFERENCES members(board, id)
);
