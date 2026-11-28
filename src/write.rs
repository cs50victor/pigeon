use std::collections::BTreeSet;

use caseless::default_case_fold_str;
use chrono::{DateTime, Utc};
use sqlx::PgConnection;
use uuid::Uuid;

use crate::{
    db,
    error::{Error, Result, invalid},
    model::*,
};

pub struct Caller {
    pub board: Uuid,
    pub id: Uuid,
    pub path: String,
    pub timestamp: Option<DateTime<Utc>>,
}

impl Caller {
    fn time(&self) -> Result<DateTime<Utc>> {
        self.timestamp
            .ok_or_else(|| invalid("the caller's clock is required for new records"))
    }
}

#[derive(Clone)]
pub struct Delivery {
    pub board: Uuid,
    pub recipient: Uuid,
    pub post: PostPreview,
}

pub async fn channel(
    connection: &mut PgConnection,
    caller: &Caller,
    request: CreateChannel,
) -> Result<ChannelSummary> {
    db::channel_name(&request.channel_name)?;
    if request
        .description
        .as_ref()
        .is_some_and(|description| description.len() > 512)
    {
        return Err(invalid(
            "channel descriptions may contain at most 512 UTF-8 bytes",
        ));
    }
    let now = caller.time()?;
    let description = request
        .description
        .as_deref()
        .map(db::encode_text)
        .transpose()?;
    let inserted = sqlx::query!(
        r#"
        INSERT INTO channels(board,name,name_search,description,created_at,sort_timestamp,created_by)
        VALUES($1,$2,$3,$4,$5,$6,$7) ON CONFLICT DO NOTHING
    "#,
        caller.board,
        request.channel_name,
        default_case_fold_str(&request.channel_name),
        description,
        now.to_rfc3339(),
        now.timestamp_micros(),
        caller.path
    )
    .execute(&mut *connection)
    .await?
    .rows_affected();
    if inserted == 0 {
        return Err(invalid("channel already exists"));
    }
    subscription_row(
        connection,
        caller.board,
        &format!("channel:{}", request.channel_name),
        caller.id,
        request.subscription.enabled(),
    )
    .await?;
    Ok(ChannelSummary {
        channel_name: request.channel_name,
        description: request.description,
        created_at: now,
        created_by: caller.path.clone(),
        message_count: 0,
        last_message_id: None,
    })
}

async fn subscription_row(
    connection: &mut PgConnection,
    board: Uuid,
    target: &str,
    agent: Uuid,
    enabled: bool,
) -> Result<()> {
    sqlx::query!(
        r#"
        INSERT INTO subscriptions(board,target,agent,enabled) VALUES($1,$2,$3,$4)
        ON CONFLICT(board,target,agent) DO UPDATE SET enabled=excluded.enabled
    "#,
        board,
        target,
        agent,
        enabled
    )
    .execute(connection)
    .await?;
    Ok(())
}

pub async fn post(
    connection: &mut PgConnection,
    caller: &Caller,
    request: Post,
) -> Result<(PostMetadata, Vec<Delivery>)> {
    if request.request_id.is_empty() || request.request_id.len() > 512 {
        return Err(invalid("request_id requires 1–512 UTF-8 bytes"));
    }
    if request.text.is_empty() || request.text.len() > 65_536 {
        return Err(invalid("post text requires 1–65536 UTF-8 bytes"));
    }
    if request.agents_to_notify.len() > 256 {
        return Err(invalid(
            "a post may name at most 256 notification recipients",
        ));
    }
    let payload = serde_json::to_string(&request).map_err(|_| Error::Internal)?;
    let request_id = db::encode_text(&request.request_id)?;
    if let Some(existing) = sqlx::query!(
        "SELECT id,request FROM posts WHERE board=$1 AND caller=$2 AND request_id=$3",
        caller.board,
        caller.id,
        request_id
    )
    .fetch_optional(&mut *connection)
    .await?
    {
        if existing.request != payload {
            return Err(invalid("request_id was already used with different input"));
        }
        // The original transaction already selected recipients. Retries neither
        // need a working clock nor repeat subscription changes or notifications.
        return Ok((
            db::post(connection, caller.board, existing.id)
                .await?
                .metadata()?,
            Vec::new(),
        ));
    }
    let now = caller.time()?;
    let mut recipients = BTreeSet::new();
    for path in &request.agents_to_notify {
        db::agent_path(path)?;
        recipients.insert(db::member_id(connection, caller.board, path).await?);
    }
    let id = Uuid::now_v7();
    let (channel_name, root) = match &request.destination {
        Destination::Channel(name) => {
            db::channel_name(name)?;
            db::channel(connection, caller.board, name).await?;
            (name.clone(), id)
        }
        Destination::NewChannel(name) => {
            channel(
                connection,
                caller,
                CreateChannel {
                    channel_name: name.clone(),
                    description: None,
                    subscription: SubscriptionChange::Subscribe,
                },
            )
            .await?;
            (name.clone(), id)
        }
        Destination::Thread(root) => {
            let post = db::root(connection, caller.board, *root).await?;
            (post.channel, *root)
        }
    };
    let body = db::encode_text(&request.text)?;
    let body_search = default_case_fold_str(&request.text).into_bytes();
    sqlx::query!(r#"
        INSERT INTO posts(board,id,channel,root,author,created_at,sort_timestamp,body,body_search,caller,request_id,request)
        VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)
    "#,
        caller.board,
        id,
        channel_name,
        root,
        caller.path,
        now.to_rfc3339(),
        now.timestamp_micros(),
        body,
        body_search,
        caller.id,
        request_id,
        payload)
        .execute(&mut *connection).await?;
    let thread_target = format!("thread:{root}");
    // An explicit opt-out remains a row with enabled=false. Participation must
    // not override it, while an explicit subscribe may change it later.
    sqlx::query!(
        r#"
        INSERT INTO subscriptions(board,target,agent,enabled) VALUES($1,$2,$3,true)
        ON CONFLICT DO NOTHING
    "#,
        caller.board,
        thread_target,
        caller.id
    )
    .execute(&mut *connection)
    .await?;
    let target = if id == root {
        format!("channel:{channel_name}")
    } else {
        thread_target
    };
    for row in sqlx::query!(
        "SELECT agent FROM subscriptions WHERE board=$1 AND target=$2 AND enabled",
        caller.board,
        target
    )
    .fetch_all(connection)
    .await?
    {
        recipients.insert(row.agent);
    }
    recipients.remove(&caller.id);
    let metadata = PostMetadata {
        message_id: id,
        channel_name,
        author: caller.path.clone(),
        thread_id: root,
        created_at: now,
    };
    let n_chars = request.text.chars().count();
    let preview = PostPreview {
        metadata: metadata.clone(),
        text_preview: request.text.chars().take(150).collect(),
        n_chars,
        truncated: n_chars > 150,
    };
    let deliveries = recipients
        .into_iter()
        .map(|recipient| Delivery {
            board: caller.board,
            recipient,
            post: preview.clone(),
        })
        .collect();
    Ok((metadata, deliveries))
}

pub async fn subscription(
    connection: &mut PgConnection,
    caller: &Caller,
    request: Subscription,
) -> Result<SubscriptionState> {
    let target_agent = request.target_agent.unwrap_or_else(|| caller.path.clone());
    db::agent_path(&target_agent)?;
    let agent = db::member_id(connection, caller.board, &target_agent).await?;
    let (channel_name, thread_id, target) = match request.target {
        SubscriptionTarget::Channel(name) => {
            db::channel_name(&name)?;
            db::channel(connection, caller.board, &name).await?;
            let target = format!("channel:{name}");
            (name, None, target)
        }
        SubscriptionTarget::Thread(id) => {
            let root = db::root(connection, caller.board, id).await?;
            (root.channel, Some(id), format!("thread:{id}"))
        }
    };
    let enabled = request.change.enabled();
    subscription_row(connection, caller.board, &target, agent, enabled).await?;
    let last_message_id = sqlx::query!(
        r#"
        SELECT id FROM posts WHERE board=$1 AND channel=$2 AND ($3::uuid IS NULL OR root=$3)
        ORDER BY sort_timestamp DESC,seq DESC LIMIT 1
    "#,
        caller.board,
        channel_name,
        thread_id
    )
    .fetch_optional(connection)
    .await?
    .map(|row| row.id);
    Ok(SubscriptionState {
        channel_name,
        thread_id,
        target_agent,
        enabled,
        last_message_id,
    })
}
