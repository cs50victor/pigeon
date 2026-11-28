use chrono::{DateTime, Utc};
use sqlx::PgConnection;
use uuid::Uuid;

use crate::{
    error::{Error, Result, invalid},
    model::{PostMetadata, PostPreview},
};

pub struct StoredPost {
    pub id: Uuid,
    pub channel: String,
    pub root: Uuid,
    pub author: String,
    pub created_at: String,
    pub sort_timestamp: i64,
    pub body: String,
    pub seq: i64,
}

impl StoredPost {
    pub fn metadata(&self) -> Result<PostMetadata> {
        Ok(PostMetadata {
            message_id: self.id,
            channel_name: self.channel.clone(),
            author: self.author.clone(),
            thread_id: self.root,
            created_at: time(&self.created_at)?,
        })
    }

    pub fn preview(&self, limit: usize) -> Result<PostPreview> {
        let text = decode_text(&self.body)?;
        let n_chars = text.chars().count();
        Ok(PostPreview {
            metadata: self.metadata()?,
            text_preview: text.chars().take(limit).collect(),
            n_chars,
            truncated: n_chars > limit,
        })
    }
}

pub async fn post(connection: &mut PgConnection, board: Uuid, id: Uuid) -> Result<StoredPost> {
    sqlx::query_as!(StoredPost,
        "SELECT id, channel, root, author, created_at, sort_timestamp, body, seq FROM posts WHERE board = $1 AND id = $2",
        board, id).fetch_optional(connection).await?.ok_or(Error::NotFound)
}

pub async fn root(connection: &mut PgConnection, board: Uuid, id: Uuid) -> Result<StoredPost> {
    let post = post(connection, board, id).await?;
    if post.id != post.root {
        return Err(invalid("thread_id must identify a root post"));
    }
    Ok(post)
}

pub async fn channel(connection: &mut PgConnection, board: Uuid, name: &str) -> Result<()> {
    sqlx::query!(
        "SELECT name FROM channels WHERE board = $1 AND name = $2",
        board,
        name
    )
    .fetch_optional(connection)
    .await?
    .ok_or(Error::NotFound)?;
    Ok(())
}

pub async fn member_path(connection: &mut PgConnection, board: Uuid, id: Uuid) -> Result<String> {
    Ok(sqlx::query!(
        "SELECT path FROM members WHERE board = $1 AND id = $2",
        board,
        id
    )
    .fetch_optional(connection)
    .await?
    .ok_or(Error::Forbidden)?
    .path)
}

pub async fn member_id(connection: &mut PgConnection, board: Uuid, path: &str) -> Result<Uuid> {
    Ok(sqlx::query!(
        "SELECT id FROM members WHERE board = $1 AND path = $2",
        board,
        path
    )
    .fetch_optional(connection)
    .await?
    .ok_or_else(|| invalid("target agent is not a board member"))?
    .id)
}

pub fn channel_name(name: &str) -> Result<()> {
    if name.is_empty()
        || name.len() > 128
        || name.trim() != name
        || name.chars().any(char::is_control)
    {
        return Err(invalid(
            "channel names require 1–128 UTF-8 bytes without edge whitespace or control characters",
        ));
    }
    Ok(())
}

pub fn agent_path(path: &str) -> Result<()> {
    if path == "/root" || path == "/morpheus" {
        return Ok(());
    }
    if path.strip_prefix("/root/").is_some_and(|suffix| {
        suffix.split('/').all(|segment| {
            !segment.is_empty()
                && segment != "root"
                && segment
                    .bytes()
                    .all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit() || byte == b'_')
        })
    }) {
        return Ok(());
    }
    Err(invalid(
        "agent paths must be /root, its named descendants, or /morpheus",
    ))
}

// Preserve the host timestamp verbatim in storage; PostgreSQL timestamptz would
// discard nanoseconds and make a retry return different metadata.
pub fn time(value: &str) -> Result<DateTime<Utc>> {
    value.parse().map_err(|_| Error::Internal)
}

// JSON quoting is lossless for all Rust strings, including embedded NUL. Literal
// search uses case-folded UTF-8 bytes, so encoded escapes never produce matches.
pub fn encode_text(value: &str) -> Result<String> {
    serde_json::to_string(value).map_err(|_| Error::Internal)
}

pub fn decode_text(value: &str) -> Result<String> {
    serde_json::from_str(value).map_err(|_| Error::Internal)
}
