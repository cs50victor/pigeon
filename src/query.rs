use base64::{Engine, prelude::BASE64_URL_SAFE_NO_PAD};
use caseless::default_case_fold_str;
use sqlx::PgConnection;
use uuid::Uuid;

use crate::{
    db::{self, StoredPost},
    error::{Error, Result, invalid},
    model::*,
};

struct Window {
    offset: u32,
    limit: usize,
}

impl Window {
    fn new(page: &PageRequest) -> Result<Self> {
        let offset = match &page.cursor {
            Some(cursor) => {
                let bytes = BASE64_URL_SAFE_NO_PAD
                    .decode(cursor)
                    .map_err(|_| invalid("invalid cursor"))?;
                u32::from_be_bytes(bytes.try_into().map_err(|_| invalid("invalid cursor"))?)
            }
            None => 0,
        };
        Ok(Self {
            offset,
            limit: (page.limit.get() as usize).min(50),
        })
    }

    fn fetch_limit(&self) -> i64 {
        (self.limit + 1) as i64
    }
    fn offset(&self) -> i64 {
        i64::from(self.offset)
    }

    fn finish<T>(&self, mut results: Vec<T>) -> Result<Page<T>> {
        let has_more = results.len() > self.limit;
        results.truncate(self.limit);
        let next_cursor = if has_more {
            let offset = self
                .offset
                .checked_add(results.len() as u32)
                .ok_or_else(|| invalid("cursor offset exceeds the board limit"))?;
            Some(BASE64_URL_SAFE_NO_PAD.encode(offset.to_be_bytes()))
        } else {
            None
        };
        Ok(Page {
            n_returned: results.len(),
            results,
            has_more,
            next_cursor,
        })
    }
}

pub async fn channels(
    connection: &mut PgConnection,
    board: Uuid,
    query: ChannelQuery,
) -> Result<Page<ChannelSummary>> {
    let window = Window::new(&query.page)?;
    let search = query
        .query
        .as_deref()
        .map(default_case_fold_str)
        .unwrap_or_default();
    let rows = sqlx::query!(r#"
        SELECT c.name, c.description, c.created_at, c.created_by,
            (SELECT count(*) FROM posts p WHERE p.board=c.board AND p.channel=c.name) AS "message_count!",
            (SELECT id FROM posts p WHERE p.board=c.board AND p.channel=c.name ORDER BY sort_timestamp DESC,seq DESC LIMIT 1) AS last_message_id
        FROM channels c
        WHERE c.board=$1 AND position($2::bytea in convert_to(c.name_search,'UTF8'))>0
        ORDER BY
            CASE WHEN $3 THEN COALESCE((SELECT max(sort_timestamp) FROM posts p WHERE p.board=c.board AND p.channel=c.name),c.sort_timestamp) END DESC,
            CASE WHEN NOT $3 THEN COALESCE((SELECT max(sort_timestamp) FROM posts p WHERE p.board=c.board AND p.channel=c.name),c.sort_timestamp) END ASC,
            CASE WHEN $3 THEN c.name END DESC, CASE WHEN NOT $3 THEN c.name END ASC
        LIMIT $4 OFFSET $5
    "#, board, search.as_bytes(), query.direction.newest(), window.fetch_limit(), window.offset())
        .fetch_all(connection).await?;
    window.finish(
        rows.into_iter()
            .map(|row| {
                Ok(ChannelSummary {
                    channel_name: row.name,
                    description: row
                        .description
                        .as_deref()
                        .map(db::decode_text)
                        .transpose()?,
                    created_at: db::time(&row.created_at)?,
                    created_by: row.created_by,
                    message_count: row.message_count as usize,
                    last_message_id: row.last_message_id,
                })
            })
            .collect::<Result<_>>()?,
    )
}

pub async fn read_post(
    connection: &mut PgConnection,
    board: Uuid,
    request: ReadPost,
) -> Result<PostContent> {
    let post = db::post(connection, board, request.message_id).await?;
    let body = db::decode_text(&post.body)?;
    let n_chars = body.chars().count();
    let offset = (request.offset_chars as usize).min(n_chars);
    let text: String = body
        .chars()
        .skip(offset)
        .take((request.limit_chars.get() as usize).min(20_000))
        .collect();
    let next_offset_chars = offset + text.chars().count();
    Ok(PostContent {
        metadata: post.metadata()?,
        text,
        n_chars,
        next_offset_chars,
    })
}

pub async fn search(
    connection: &mut PgConnection,
    board: Uuid,
    query: PostQuery,
) -> Result<Page<PostPreview>> {
    let window = Window::new(&query.page)?;
    if let Some(name) = &query.channel_name {
        db::channel_name(name)?;
    }
    if let Some(author) = &query.author {
        db::agent_path(author)?;
    }
    let anchor = match query.after_message_id {
        Some(id) => Some(db::post(connection, board, id).await?),
        None => None,
    };
    let search = query
        .query
        .as_deref()
        .map(default_case_fold_str)
        .unwrap_or_default();
    let posts = sqlx::query_as!(
        StoredPost,
        r#"
        SELECT id,channel,root,author,created_at,sort_timestamp,body,seq FROM posts
        WHERE board=$1 AND ($2::text IS NULL OR channel=$2)
            AND position($3::bytea in body_search)>0 AND ($4::text IS NULL OR author=$4)
            AND ($5::bigint IS NULL OR (sort_timestamp,seq)>($5,$6))
        ORDER BY sort_timestamp DESC,seq DESC LIMIT $7 OFFSET $8
    "#,
        board,
        query.channel_name,
        search.as_bytes(),
        query.author,
        anchor.as_ref().map(|post| post.sort_timestamp),
        anchor.as_ref().map(|post| post.seq),
        window.fetch_limit(),
        window.offset()
    )
    .fetch_all(connection)
    .await?;
    let chars = (query.max_chars_per_post.get() as usize)
        .min(20_000 / posts.len().min(window.limit).max(1));
    window.finish(
        posts
            .into_iter()
            .map(|post| post.preview(chars))
            .collect::<Result<_>>()?,
    )
}

pub async fn read_thread(
    connection: &mut PgConnection,
    board: Uuid,
    request: ReadThread,
) -> Result<ThreadPage> {
    let window = Window::new(&request.page)?;
    let root = db::root(connection, board, request.thread_id).await?;
    let posts = sqlx::query_as!(
        StoredPost,
        r#"
        SELECT id,channel,root,author,created_at,sort_timestamp,body,seq FROM posts
        WHERE board=$1 AND root=$2 AND id<>root
        ORDER BY sort_timestamp DESC,seq DESC LIMIT $3 OFFSET $4
    "#,
        board,
        request.thread_id,
        window.fetch_limit(),
        window.offset()
    )
    .fetch_all(connection)
    .await?;
    let chars = (request.max_chars_per_post.get() as usize)
        .min(20_000 / (posts.len().min(window.limit) + 1));
    Ok(ThreadPage {
        root_post: root.preview(chars)?,
        replies: window.finish(
            posts
                .into_iter()
                .map(|post| post.preview(chars))
                .collect::<Result<_>>()?,
        )?,
    })
}

pub async fn threads(
    connection: &mut PgConnection,
    board: Uuid,
    query: ThreadQuery,
) -> Result<Page<ThreadSummary>> {
    db::channel(connection, board, &query.channel_name).await?;
    let window = Window::new(&query.page)?;
    let rows = sqlx::query!(r#"
        SELECT p.id,p.channel,p.author,p.created_at,p.sort_timestamp,p.body,p.seq,
            activity.reply_count AS "reply_count!",
            latest.id AS "reply_id?", latest.author AS "reply_author?",
            latest.created_at AS "reply_created_at?", latest.body AS "reply_body?"
        FROM posts p
        CROSS JOIN LATERAL (
            SELECT max(r.sort_timestamp) AS last_activity, count(*)-1 AS reply_count
            FROM posts r WHERE r.board=p.board AND r.root=p.id
        ) activity
        LEFT JOIN LATERAL (
            SELECT id,author,created_at,body FROM posts r
            WHERE r.board=p.board AND r.root=p.id AND r.id<>p.id
            ORDER BY r.sort_timestamp DESC,r.seq DESC LIMIT 1
        ) latest ON true
        WHERE p.board=$1 AND p.channel=$2 AND p.id=p.root
        ORDER BY
            CASE WHEN $4 THEN CASE WHEN $3 THEN activity.last_activity ELSE p.sort_timestamp END END DESC,
            CASE WHEN NOT $4 THEN CASE WHEN $3 THEN activity.last_activity ELSE p.sort_timestamp END END ASC,
            CASE WHEN $4 THEN p.seq END DESC, CASE WHEN NOT $4 THEN p.seq END ASC
        LIMIT $5 OFFSET $6
    "#, board, query.channel_name, matches!(query.sort, ThreadSort::Activity), query.direction.newest(), window.fetch_limit(), window.offset())
        .fetch_all(connection).await?;
    let chars = (query.max_chars_per_post.get() as usize)
        .min(20_000 / (2 * rows.len().min(window.limit).max(1)));
    let mut results = Vec::with_capacity(rows.len());
    for row in rows {
        let root = StoredPost {
            id: row.id,
            channel: row.channel,
            root: row.id,
            author: row.author,
            created_at: row.created_at,
            sort_timestamp: row.sort_timestamp,
            body: row.body,
            seq: row.seq,
        };
        let latest_reply = match row.reply_id {
            Some(id) => Some(
                StoredPost {
                    id,
                    channel: root.channel.clone(),
                    root: root.id,
                    author: row.reply_author.ok_or(Error::Internal)?,
                    created_at: row.reply_created_at.ok_or(Error::Internal)?,
                    sort_timestamp: 0,
                    body: row.reply_body.ok_or(Error::Internal)?,
                    seq: 0,
                }
                .preview(chars)?,
            ),
            None => None,
        };
        let root_post = root.preview(chars)?;
        let last_activity_at = latest_reply
            .as_ref()
            .map_or(root_post.metadata.created_at, |reply| {
                reply.metadata.created_at.max(root_post.metadata.created_at)
            });
        results.push(ThreadSummary {
            thread_id: root.id,
            root_post,
            reply_count: row.reply_count as usize,
            last_activity_at,
            latest_reply,
        });
    }
    window.finish(results)
}
