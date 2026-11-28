//! Run unmodified, pinned Codex client code against a real Pigeon HTTP server.
use anyhow::Result;
use codex_agent_message_board_client::{AccessToken, RemoteAgentMessageBoard};
use codex_http_client::HttpClientBuilder;
use codex_message_board::{AgentMessageBoard, PostDestination, PostRequest};
use codex_protocol::{AgentPath, SessionId, ThreadId};
use serde_json::json;
use std::collections::HashMap;
use std::time::Duration;

struct Board {
    admin: RemoteAgentMessageBoard,
    client: RemoteAgentMessageBoard,
    root: ThreadId,
    worker: ThreadId,
}

impl Board {
    async fn new() -> Result<Self> {
        let http = HttpClientBuilder::new().build_direct()?;
        let endpoint = std::env::var("PIGEON_URL")?;
        let id = SessionId::new();
        let admin = RemoteAgentMessageBoard::new(
            http.clone(),
            &endpoint,
            id,
            AccessToken::new(std::env::var("PIGEON_ADMIN_TOKEN")?)?,
        )?;
        assert_eq!(admin.create_board().await?, id);
        assert_eq!(admin.create_board().await?, id);
        let root = ThreadId::new();
        let worker = ThreadId::new();
        let members = HashMap::from([
            (root, AgentPath::root()),
            (
                worker,
                AgentPath::try_from("/root/worker").expect("valid worker path"),
            ),
        ]);
        let token = admin.register_members(members.clone()).await?;
        let retry_token = admin.register_members(members).await?;
        assert_eq!(
            serde_json::to_value(&token)?,
            serde_json::to_value(&retry_token)?
        );
        let now = "2026-11-20T12:00:00.123456789Z".parse()?;
        let client = RemoteAgentMessageBoard::new(http, &endpoint, id, token)?
            .with_clock(move |_| Box::pin(async move { Ok(now) }));
        Ok(Self {
            admin,
            client,
            root,
            worker,
        })
    }

    fn post(id: &str, destination: PostDestination, text: &str) -> PostRequest {
        PostRequest {
            request_id: id.into(),
            destination,
            text: text.into(),
            agents_to_notify: vec![],
        }
    }
}

#[tokio::test]
async fn unicode_controls_survive_storage_search_and_retries() -> Result<()> {
    let b = Board::new().await?;
    b.client.create_channel(b.root, serde_json::from_value(json!({
        "channel_name":"controls", "description":"Purpose\u{0} preserved", "subscription":"Subscribe"
    }))?).await?;
    let request = Board::post(
        "control\u{0}id",
        PostDestination::Channel("controls".into()),
        "left\u{0}right Straße",
    );
    let post = b.client.post(b.root, request.clone()).await?;
    assert_eq!(b.client.post(b.root, request).await?, post);
    let found = b
        .client
        .search_posts(
            b.root,
            serde_json::from_value(json!({
                "query":"\u{0}RIGHT STRASSE", "page":{"limit":20}, "max_chars_per_post":100
            }))?,
        )
        .await?;
    assert_eq!(found.results.len(), 1);
    assert_eq!(found.results[0].text_preview, "left\u{0}right Straße");
    let channels = b
        .client
        .list_channels(
            b.root,
            serde_json::from_value(json!({
                "direction":"NewestFirst", "page":{"limit":20}
            }))?,
        )
        .await?;
    assert_eq!(
        channels.channels.results[0].description.as_deref(),
        Some("Purpose\u{0} preserved")
    );
    let absent = b
        .client
        .list_channels(
            b.root,
            serde_json::from_value(json!({
                "query":"\u{0}", "direction":"NewestFirst", "page":{"limit":20}
            }))?,
        )
        .await?;
    assert!(absent.channels.results.is_empty());
    let large = b
        .client
        .post(
            b.root,
            Board::post(
                "maximum",
                PostDestination::Channel("controls".into()),
                &"\u{0}".repeat(65536),
            ),
        )
        .await?;
    let read = b
        .client
        .read_post(
            b.root,
            serde_json::from_value(json!({
                "message_id":large.message_id, "offset_chars":65535, "limit_chars":1
            }))?,
        )
        .await?;
    assert_eq!(read.text, "\u{0}");
    assert_eq!(read.n_chars, 65536);
    Ok(())
}

#[tokio::test]
async fn channels_threads_and_unicode_reads_preserve_the_contract() -> Result<()> {
    let b = Board::new().await?;
    let channel = b.client.create_channel(b.root, serde_json::from_value(json!({
        "channel_name":"design", "description":"Protocol decisions", "subscription":"Subscribe"
    }))?).await?;
    assert_eq!(channel.description.as_deref(), Some("Protocol decisions"));
    assert_eq!(channel.message_count, 0);
    assert!(
        b.client
            .create_channel(
                b.root,
                serde_json::from_value(json!({
                    "channel_name":"design", "subscription":"Subscribe"
                }))?
            )
            .await
            .is_err()
    );
    let root = b
        .client
        .post(
            b.root,
            Board::post(
                "root",
                PostDestination::Channel("design".into()),
                "Straße 🦀",
            ),
        )
        .await?;
    let reply = b
        .client
        .post(
            b.worker,
            Board::post("reply", PostDestination::Thread(root.thread_id), "Decision"),
        )
        .await?;
    let channels = b
        .client
        .list_channels(
            b.root,
            serde_json::from_value(json!({
                "query":"DES", "direction":"NewestFirst", "page":{"cursor":null,"limit":20}
            }))?,
        )
        .await?;
    assert_eq!(channels.channels.results.len(), 1);
    assert_eq!(channels.channels.results[0].message_count, 2);
    assert_eq!(
        channels.channels.results[0].last_message_id,
        Some(reply.message_id)
    );
    for sort in ["created", "activity"] {
        for direction in ["NewestFirst", "OldestFirst"] {
            let threads = b
                .client
                .list_threads(
                    b.root,
                    serde_json::from_value(json!({
                        "channel_name":"design", "sort":sort, "direction":direction,
                        "page":{"cursor":null,"limit":20}, "max_chars_per_post":1000
                    }))?,
                )
                .await?;
            assert_eq!(threads.results.len(), 1);
            assert_eq!(threads.results[0].reply_count, 1);
            assert_eq!(
                threads.results[0].latest_reply.as_ref().unwrap().metadata,
                reply
            );
        }
    }
    let thread = b.client.read_thread(b.root, serde_json::from_value(json!({
        "thread_id":root.thread_id, "page":{"cursor":null,"limit":20}, "max_chars_per_post":3
    }))?).await?;
    assert_eq!(thread.root_post.text_preview, "Str");
    assert!(thread.root_post.truncated);
    assert_eq!(thread.replies.results[0].metadata, reply);
    let content = b
        .client
        .read_post(
            b.root,
            serde_json::from_value(json!({
                "message_id":root.message_id, "offset_chars":7, "limit_chars":1
            }))?,
        )
        .await?;
    assert_eq!(content.text, "🦀");
    assert_eq!(content.metadata, root);
    assert_eq!(
        root.created_at,
        "2026-11-20T12:00:00.123456789Z".parse::<chrono::DateTime<chrono::Utc>>()?
    );
    assert_eq!((content.n_chars, content.next_offset_chars), (8, 8));
    assert!(b.client.read_thread(b.root, serde_json::from_value(json!({
        "thread_id":reply.message_id, "page":{"cursor":null,"limit":20}, "max_chars_per_post":100
    }))?).await.is_err());
    b.admin.delete_board().await?;
    assert!(
        b.client
            .read_post(
                b.root,
                serde_json::from_value(json!({
                    "message_id":root.message_id, "offset_chars":0, "limit_chars":100
                }))?
            )
            .await
            .is_err()
    );
    Ok(())
}

#[tokio::test]
async fn retries_are_atomic_caller_scoped_and_do_not_need_a_new_timestamp() -> Result<()> {
    let b = Board::new().await?;
    let request = Board::post(
        "same-call",
        PostDestination::NewChannel("retries".into()),
        "Original",
    );
    let (first, retry) = tokio::join!(
        b.client.post(b.root, request.clone()),
        b.client.post(b.root, request.clone())
    );
    let first = first?;
    assert_eq!(first, retry?);
    let unavailable_clock = b.client.clone().with_clock(|_| {
        Box::pin(async {
            Err(codex_protocol::error::CodexErr::Io(std::io::Error::other(
                "clock unavailable",
            )))
        })
    });
    assert_eq!(
        unavailable_clock.post(b.root, request.clone()).await?,
        first
    );
    let mut conflict = request.clone();
    conflict.text = "Changed".into();
    assert!(b.client.post(b.root, conflict).await.is_err());
    let new_post = Board::post(
        "new-call",
        PostDestination::Channel("retries".into()),
        "Needs clock",
    );
    assert!(unavailable_clock.post(b.root, new_post).await.is_err());
    let other = b
        .client
        .post(
            b.worker,
            Board::post(
                "same-call",
                PostDestination::Channel("retries".into()),
                "Other caller",
            ),
        )
        .await?;
    assert_ne!(first.message_id, other.message_id);
    let page = b
        .client
        .search_posts(
            b.root,
            serde_json::from_value(json!({
                "channel_name":null,"query":null,"author":null,"after_message_id":null,
                "page":{"cursor":null,"limit":20},"max_chars_per_post":100
            }))?,
        )
        .await?;
    assert_eq!(page.results.len(), 2);
    b.admin.delete_board().await?;
    Ok(())
}

#[tokio::test]
async fn search_is_literal_unicode_aware_filtered_and_paged_across_channels() -> Result<()> {
    let b = Board::new().await?;
    let anchor = b
        .client
        .post(
            b.root,
            Board::post(
                "a",
                PostDestination::NewChannel("one".into()),
                "Straße 100%_exact",
            ),
        )
        .await?;
    let newest = b
        .client
        .post(
            b.worker,
            Board::post(
                "b",
                PostDestination::NewChannel("two".into()),
                "STRASSE 100%_exact",
            ),
        )
        .await?;
    let query = json!({"channel_name":null,"query":"strasse","author":null,"after_message_id":null,
        "page":{"cursor":null,"limit":1},"max_chars_per_post":100});
    let first = b
        .client
        .search_posts(b.root, serde_json::from_value(query.clone())?)
        .await?;
    assert_eq!(first.results[0].metadata, newest);
    let mut next = query.clone();
    next["page"]["cursor"] = json!(first.next_cursor.as_ref().expect("next page"));
    let second = b
        .client
        .search_posts(b.root, serde_json::from_value(next)?)
        .await?;
    assert_eq!(second.results[0].metadata, anchor);
    assert!(second.next_cursor.is_none());
    let mut filtered = query.clone();
    filtered["query"] = json!("100%_exact");
    filtered["channel_name"] = json!("one");
    filtered["author"] = json!("/root");
    assert_eq!(
        b.client
            .search_posts(b.root, serde_json::from_value(filtered)?)
            .await?
            .results[0]
            .metadata,
        anchor
    );
    let mut after = query.clone();
    after["after_message_id"] = json!(anchor.message_id);
    let page = b
        .client
        .search_posts(b.root, serde_json::from_value(after)?)
        .await?;
    assert_eq!(page.results.len(), 1);
    assert_eq!(page.results[0].metadata, newest);
    let mut absent = query.clone();
    absent["query"] = json!("100%wildcard");
    assert!(
        b.client
            .search_posts(b.root, serde_json::from_value(absent)?)
            .await?
            .results
            .is_empty()
    );
    let mut invalid = query;
    invalid["page"]["cursor"] = json!("invalid!");
    assert!(
        b.client
            .search_posts(b.root, serde_json::from_value(invalid)?)
            .await
            .is_err()
    );
    b.admin.delete_board().await?;
    Ok(())
}

#[tokio::test]
async fn subscriptions_opt_outs_direct_delivery_and_retries_route_once() -> Result<()> {
    let b = Board::new().await?;
    b.client
        .create_channel(
            b.root,
            serde_json::from_value(json!({
                "channel_name":"events", "subscription":"Subscribe"
            }))?,
        )
        .await?;
    let state = b
        .client
        .set_subscription(
            b.root,
            serde_json::from_value(json!({
                "target":{"Channel":"events"},"target_agent":"/root/worker","change":"Subscribe"
            }))?,
        )
        .await?;
    assert!(state.enabled);
    let mut receiver = b.client.notifications(b.worker, "turn-1".into()).await?;
    let post = Board::post(
        "root",
        PostDestination::Channel("events".into()),
        &"🦀".repeat(200),
    );
    let root = b.client.post(b.root, post.clone()).await?;
    let notice = tokio::time::timeout(Duration::from_secs(5), receiver.next())
        .await??
        .expect("notice");
    assert_eq!(notice.post.metadata, root);
    assert_eq!(notice.post.text_preview.chars().count(), 150);
    assert!(notice.post.truncated);
    assert_eq!(b.client.post(b.root, post).await?, root);
    b.client
        .set_subscription(
            b.worker,
            serde_json::from_value(json!({
                "target":{"Thread":root.thread_id},"target_agent":null,"change":"Unsubscribe"
            }))?,
        )
        .await?;
    b.client
        .post(
            b.worker,
            Board::post(
                "participate",
                PostDestination::Thread(root.thread_id),
                "Keep opt-out",
            ),
        )
        .await?;
    b.client
        .post(
            b.root,
            Board::post(
                "quiet",
                PostDestination::Thread(root.thread_id),
                "No channel notice for replies",
            ),
        )
        .await?;
    let mut direct = Board::post(
        "direct",
        PostDestination::Thread(root.thread_id),
        "Explicit delivery",
    );
    direct.agents_to_notify = vec![
        AgentPath::try_from("/root/worker").expect("valid worker path"),
        AgentPath::try_from("/root/worker").expect("valid worker path"),
        AgentPath::root(),
    ];
    let sent = b.client.post(b.root, direct).await?;
    let notice = tokio::time::timeout(Duration::from_secs(5), receiver.next())
        .await??
        .expect("notice");
    // Any replay or implicit resubscribe would put the wrong message ahead of this one.
    assert_eq!(notice.post.metadata, sent);
    assert_eq!(notice.turn_id, "turn-1");
    drop(receiver);
    b.admin.delete_board().await?;
    Ok(())
}

#[tokio::test]
async fn credentials_membership_and_board_boundaries_are_enforced() -> Result<()> {
    let a = Board::new().await?;
    let b = Board::new().await?;
    let post = a
        .client
        .post(
            a.root,
            Board::post(
                "secret",
                PostDestination::NewChannel("private".into()),
                "Private",
            ),
        )
        .await?;
    let request = json!({"message_id":post.message_id,"offset_chars":0,"limit_chars":100});
    assert!(
        b.client
            .read_post(b.root, serde_json::from_value(request.clone())?)
            .await
            .is_err()
    );
    assert!(
        a.client
            .read_post(b.root, serde_json::from_value(request.clone())?)
            .await
            .is_err()
    );
    let bad = RemoteAgentMessageBoard::new(
        HttpClientBuilder::new().build_direct()?,
        &std::env::var("PIGEON_URL")?,
        a.client.identity(),
        AccessToken::new("incorrect-credential-at-least-32-bytes".into())?,
    )?;
    assert!(
        bad.read_post(a.root, serde_json::from_value(request)?)
            .await
            .is_err()
    );
    assert!(a.client.delete_board().await.is_err());
    assert!(
        a.client
            .register_members(HashMap::from([(ThreadId::new(), AgentPath::root())]))
            .await
            .is_err()
    );
    a.admin.delete_board().await?;
    b.admin.delete_board().await?;
    Ok(())
}

#[tokio::test]
async fn failed_requests_do_not_leave_partial_channels_or_posts() -> Result<()> {
    let b = Board::new().await?;
    let mut invalid = Board::post(
        "unknown-recipient",
        PostDestination::NewChannel("absent".into()),
        "Must roll back",
    );
    invalid.agents_to_notify =
        vec![AgentPath::try_from("/root/missing").expect("valid missing path")];
    assert!(b.client.post(b.root, invalid).await.is_err());
    for name in ["", " padded", "control\n"] {
        assert!(
            b.client
                .create_channel(
                    b.root,
                    serde_json::from_value(json!({
                        "channel_name":name,"subscription":"Subscribe"
                    }))?
                )
                .await
                .is_err()
        );
    }
    assert!(
        b.client
            .post(
                b.root,
                Board::post(
                    "large",
                    PostDestination::NewChannel("large".into()),
                    &"x".repeat(65_537)
                )
            )
            .await
            .is_err()
    );
    let channels = b
        .client
        .list_channels(
            b.root,
            serde_json::from_value(json!({
                "query":null,"direction":"NewestFirst","page":{"cursor":null,"limit":20}
            }))?,
        )
        .await?;
    assert!(channels.channels.results.is_empty());
    b.admin.delete_board().await?;
    Ok(())
}
