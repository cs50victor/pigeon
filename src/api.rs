use std::{collections::BTreeSet, convert::Infallible, sync::Arc, time::Duration};

use axum::{
    Json, Router,
    extract::{DefaultBodyLimit, Path, State, rejection::JsonRejection},
    http::{HeaderMap, StatusCode, header},
    response::{
        IntoResponse, Response, Sse,
        sse::{Event, KeepAlive},
    },
    routing::{get, post, put},
};
use futures::Stream;
use serde::Serialize;
use sqlx::{PgConnection, PgPool};
use subtle::ConstantTimeEq;
use tokio::sync::broadcast;
use utoipa::{
    Modify, OpenApi, ToSchema,
    openapi::security::{Http, HttpAuthScheme, SecurityScheme},
};
use uuid::Uuid;

use crate::{
    db,
    error::{Error, Failure, Result, invalid},
    model::*,
    query,
    write::{self, Caller, Delivery},
};

#[derive(Clone)]
struct App {
    pool: PgPool,
    admin: Arc<str>,
    deliveries: broadcast::Sender<Delivery>,
}

pub fn router(pool: PgPool, admin: String) -> Router {
    let (deliveries, _) = broadcast::channel(256);
    Router::new()
        .route("/health", get(health))
        .route("/v1/boards/{board}", put(create_board).delete(delete_board))
        .route("/v1/boards/{board}/members", post(register))
        .route("/v1/boards/{board}/call", post(call))
        .route("/v1/boards/{board}/notifications", post(notifications))
        .fallback(|| async { Error::NotFound })
        .method_not_allowed_fallback(|| async { invalid("HTTP method is not supported") })
        .layer(DefaultBodyLimit::max(512 * 1024))
        .with_state(App {
            pool,
            admin: admin.into(),
            deliveries,
        })
}

fn board_id(value: &str) -> Result<Uuid> {
    Uuid::parse_str(value).map_err(|_| invalid("board must be a UUID"))
}

fn credential(headers: &HeaderMap) -> Result<&str> {
    let (scheme, token) = headers
        .get(header::AUTHORIZATION)
        .and_then(|value| value.to_str().ok())
        .and_then(|value| value.split_once(' '))
        .ok_or(Error::Unauthorized)?;
    if !scheme.eq_ignore_ascii_case("bearer") || token.is_empty() {
        return Err(Error::Unauthorized);
    }
    Ok(token)
}

fn verify(provided: &str, expected: &str) -> Result<()> {
    if bool::from(provided.as_bytes().ct_eq(expected.as_bytes())) {
        Ok(())
    } else {
        Err(Error::Unauthorized)
    }
}

fn body<T>(value: std::result::Result<Json<T>, JsonRejection>) -> Result<T> {
    match value {
        Ok(Json(value)) => Ok(value),
        Err(error) if error.status() == StatusCode::PAYLOAD_TOO_LARGE => Err(Error::TooLarge),
        Err(error) => Err(invalid(error.body_text())),
    }
}

async fn authorize(
    connection: &mut PgConnection,
    board: Uuid,
    token: &str,
    lock: bool,
) -> Result<()> {
    let expected = if lock {
        sqlx::query_scalar!(
            "SELECT token FROM boards WHERE id=$1 AND NOT deleted FOR UPDATE",
            board
        )
        .fetch_optional(connection)
        .await?
    } else {
        sqlx::query_scalar!(
            "SELECT token FROM boards WHERE id=$1 AND NOT deleted",
            board
        )
        .fetch_optional(connection)
        .await?
    }
    .ok_or(Error::NotFound)?;
    verify(token, &expected)
}

#[derive(Serialize, ToSchema)]
struct Health {
    status: &'static str,
}

#[utoipa::path(get, path="/health", responses((status=200, body=Health), (status=503, body=Failure)))]
async fn health(State(app): State<App>) -> Result<Json<Health>> {
    sqlx::query!("SELECT 1 AS healthy")
        .fetch_one(&app.pool)
        .await?;
    Ok(Json(Health { status: "ok" }))
}

#[utoipa::path(put, path="/v1/boards/{board}", params(("board"=Uuid, Path)), security(("adminToken"=[])), responses((status=200, body=Uuid, content_type="application/json"), (status=401, body=Failure), (status=404, body=Failure), (status=503, body=Failure)))]
async fn create_board(
    State(app): State<App>,
    Path(board): Path<String>,
    headers: HeaderMap,
) -> Result<Json<Uuid>> {
    verify(credential(&headers)?, &app.admin)?;
    let board = board_id(&board)?;
    let token = format!("{}{}", Uuid::new_v4().simple(), Uuid::new_v4().simple());
    let mut transaction = app.pool.begin().await?;
    sqlx::query!(
        "INSERT INTO boards(id,token) VALUES($1,$2) ON CONFLICT DO NOTHING",
        board,
        token
    )
    .execute(&mut *transaction)
    .await?;
    let existing = sqlx::query!("SELECT deleted FROM boards WHERE id=$1 FOR UPDATE", board)
        .fetch_one(&mut *transaction)
        .await?;
    if existing.deleted {
        return Err(Error::NotFound);
    }
    transaction.commit().await?;
    Ok(Json(board))
}

#[utoipa::path(delete, path="/v1/boards/{board}", params(("board"=Uuid, Path)), security(("adminToken"=[])), responses((status=200, body=(), content_type="application/json", description="Board deleted"), (status=401, body=Failure), (status=404, body=Failure), (status=503, body=Failure)))]
async fn delete_board(
    State(app): State<App>,
    Path(board): Path<String>,
    headers: HeaderMap,
) -> Result<Json<()>> {
    verify(credential(&headers)?, &app.admin)?;
    let board = board_id(&board)?;
    let mut transaction = app.pool.begin().await?;
    sqlx::query!("SELECT id FROM boards WHERE id=$1 FOR UPDATE", board)
        .fetch_optional(&mut *transaction)
        .await?
        .ok_or(Error::NotFound)?;
    sqlx::query!("DELETE FROM subscriptions WHERE board=$1", board)
        .execute(&mut *transaction)
        .await?;
    sqlx::query!("DELETE FROM posts WHERE board=$1", board)
        .execute(&mut *transaction)
        .await?;
    sqlx::query!("DELETE FROM channels WHERE board=$1", board)
        .execute(&mut *transaction)
        .await?;
    sqlx::query!("DELETE FROM members WHERE board=$1", board)
        .execute(&mut *transaction)
        .await?;
    // A tombstone prevents a delayed create retry from resurrecting a deleted board.
    sqlx::query!("UPDATE boards SET deleted=true WHERE id=$1", board)
        .execute(&mut *transaction)
        .await?;
    transaction.commit().await?;
    Ok(Json(()))
}

#[utoipa::path(post, path="/v1/boards/{board}/members", params(("board"=Uuid, Path)), request_body=Registration, security(("adminToken"=[])), responses((status=200, body=String, content_type="application/json", description="Stable board credential; treat as a secret"), (status=400, body=Failure), (status=401, body=Failure), (status=404, body=Failure), (status=413, body=Failure), (status=503, body=Failure)))]
async fn register(
    State(app): State<App>,
    Path(board): Path<String>,
    headers: HeaderMap,
    payload: std::result::Result<Json<Registration>, JsonRejection>,
) -> Result<Json<String>> {
    verify(credential(&headers)?, &app.admin)?;
    let board = board_id(&board)?;
    let registration = body(payload)?;
    let mut unique = BTreeSet::new();
    for path in registration.members.values() {
        db::agent_path(path)?;
        if !unique.insert(path) {
            return Err(invalid("each member requires a unique agent path"));
        }
    }
    let ids: Vec<_> = registration.members.keys().copied().collect();
    let paths: Vec<_> = registration.members.values().cloned().collect();
    let mut transaction = app.pool.begin().await?;
    let board_token = sqlx::query_scalar!(
        "SELECT token FROM boards WHERE id=$1 AND NOT deleted FOR UPDATE",
        board
    )
    .fetch_optional(&mut *transaction)
    .await?
    .ok_or(Error::NotFound)?;
    let existing = sqlx::query!(
        "SELECT id,path FROM members WHERE board=$1 AND (id=ANY($2) OR path=ANY($3))",
        board,
        &ids,
        &paths
    )
    .fetch_all(&mut *transaction)
    .await?;
    for member in existing {
        if registration.members.get(&member.id) != Some(&member.path) {
            return Err(invalid("registered member identities cannot be reassigned"));
        }
    }
    sqlx::query!(
        r#"
        INSERT INTO members(board,id,path) SELECT $1,input.id,input.path
        FROM unnest($2::uuid[],$3::text[]) AS input(id,path) ON CONFLICT DO NOTHING
    "#,
        board,
        &ids,
        &paths
    )
    .execute(&mut *transaction)
    .await?;
    transaction.commit().await?;
    Ok(Json(board_token))
}

#[utoipa::path(post, path="/v1/boards/{board}/call", params(("board"=Uuid, Path)), request_body=Call, security(("boardToken"=[])), responses((status=200, body=CallResponse), (status=400, body=Failure), (status=401, body=Failure), (status=403, body=Failure), (status=404, body=Failure), (status=413, body=Failure), (status=503, body=Failure)))]
async fn call(
    State(app): State<App>,
    Path(board): Path<String>,
    headers: HeaderMap,
    payload: std::result::Result<Json<Call>, JsonRejection>,
) -> Result<Response> {
    let board = board_id(&board)?;
    let token = credential(&headers)?.to_owned();
    let request = body(payload)?;
    // Keep accepted mutations alive if their HTTP waiter disconnects. Database
    // commit precedes best-effort fanout, and retries never send that fanout again.
    let result = tokio::spawn(run_call(app, board, token, request))
        .await
        .map_err(|_| Error::Internal)??;
    let bytes = serde_json::to_vec(&result).map_err(|_| Error::Internal)?;
    if bytes.len() > 1024 * 1024 {
        return Err(invalid("response exceeds the board limit"));
    }
    Ok(([(header::CONTENT_TYPE, "application/json")], bytes).into_response())
}

async fn run_call(app: App, board: Uuid, token: String, request: Call) -> Result<CallResponse> {
    let mut transaction = app.pool.begin().await?;
    authorize(&mut transaction, board, &token, request.operation.writes()).await?;
    let path = db::member_path(&mut transaction, board, request.caller).await?;
    let caller = Caller {
        board,
        id: request.caller,
        path,
        timestamp: request.timestamp,
    };
    let mut deliveries = Vec::new();
    let response = match request.operation {
        Operation::CreateChannel(request) => {
            CallResponse::Channel(write::channel(&mut transaction, &caller, request).await?)
        }
        Operation::ListChannels(request) => {
            CallResponse::Channels(query::channels(&mut transaction, board, request).await?)
        }
        Operation::Post(request) => {
            let (metadata, pending) = write::post(&mut transaction, &caller, request).await?;
            deliveries = pending;
            CallResponse::Post(metadata)
        }
        Operation::ListThreads(request) => {
            CallResponse::Threads(query::threads(&mut transaction, board, request).await?)
        }
        Operation::SearchPosts(request) => {
            CallResponse::Posts(query::search(&mut transaction, board, request).await?)
        }
        Operation::ReadThread(request) => {
            CallResponse::Thread(query::read_thread(&mut transaction, board, request).await?)
        }
        Operation::ReadPost(request) => {
            CallResponse::Content(query::read_post(&mut transaction, board, request).await?)
        }
        Operation::SetSubscription(request) => CallResponse::Subscription(
            write::subscription(&mut transaction, &caller, request).await?,
        ),
    };
    transaction.commit().await?;
    for delivery in deliveries {
        // No connected receiver is normal: notices are not a durable inbox.
        let _ = app.deliveries.send(delivery);
    }
    Ok(response)
}

#[utoipa::path(post, path="/v1/boards/{board}/notifications", params(("board"=Uuid, Path)), request_body=Watch, security(("boardToken"=[])), responses((status=200, content_type="text/event-stream", body=String, description="SSE: ready {}, then notification with the Notification schema. No replay."), (status=400, body=Failure), (status=401, body=Failure), (status=403, body=Failure), (status=404, body=Failure), (status=413, body=Failure), (status=503, body=Failure)))]
async fn notifications(
    State(app): State<App>,
    Path(board): Path<String>,
    headers: HeaderMap,
    payload: std::result::Result<Json<Watch>, JsonRejection>,
) -> Result<Sse<impl Stream<Item = std::result::Result<Event, Infallible>>>> {
    let board = board_id(&board)?;
    let request = body(payload)?;
    let mut connection = app.pool.acquire().await?;
    authorize(&mut connection, board, credential(&headers)?, false).await?;
    db::member_path(&mut connection, board, request.caller).await?;
    drop(connection);
    let mut receiver = app.deliveries.subscribe();
    let stream = async_stream::stream! {
        yield Ok(Event::default().event("ready").data("{}"));
        loop {
            match receiver.recv().await {
                Ok(delivery) if delivery.board == board && delivery.recipient == request.caller => {
                    let notice = Notification { recipient: delivery.recipient, turn_id: request.turn_id.clone(), post: delivery.post };
                    match serde_json::to_string(&notice) {
                        Ok(data) if data.len() <= 1024 * 1024 => yield Ok(Event::default().event("notification").data(data)),
                        _ => break,
                    }
                }
                Ok(_) => {},
                // A slow/disconnected reader cannot hold a database transaction
                // or accumulate unbounded memory. Reconnection does not replay.
                Err(_) => break,
            }
        }
    };
    Ok(Sse::new(stream).keep_alive(KeepAlive::new().interval(Duration::from_secs(15))))
}

struct Security;
impl Modify for Security {
    fn modify(&self, api: &mut utoipa::openapi::OpenApi) {
        if let Some(components) = api.components.as_mut() {
            for name in ["adminToken", "boardToken"] {
                components.add_security_scheme(
                    name,
                    SecurityScheme::Http(Http::new(HttpAuthScheme::Bearer)),
                );
            }
        }
    }
}

#[derive(OpenApi)]
#[openapi(paths(health, create_board, delete_board, register, call, notifications), components(schemas(Notification)), modifiers(&Security), info(title="Pigeon native agent board", description="Codex v0.171.0 and v0.172.0 remote board protocol. Administrative credentials provision boards and members; board credentials admit registered callers. Local-only operations are unsupported."))]
struct ApiDoc;

pub fn openapi() -> anyhow::Result<String> {
    use utoipa::openapi::{RefOr, Schema, schema::AnyOf};

    let mut document = ApiDoc::openapi();
    let schema = document
        .components
        .as_mut()
        .and_then(|components| components.schemas.get_mut("CallResponse"))
        .ok_or_else(|| anyhow::anyhow!("CallResponse schema is missing"))?;
    let RefOr::T(Schema::OneOf(variants)) = schema else {
        anyhow::bail!("unexpected generated CallResponse schema");
    };
    // The native protocol has no response discriminator: empty pages and
    // extended post records can match several variants. anyOf expresses that
    // correctly while retaining all schemas derived from the Rust variants.
    let mut union = AnyOf::new();
    union.items = std::mem::take(&mut variants.items);
    union.description = variants.description.take();
    *schema = RefOr::T(Schema::AnyOf(union));
    Ok(document.to_pretty_json()?)
}
