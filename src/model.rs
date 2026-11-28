use std::{collections::BTreeMap, num::NonZeroU32};

use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};
use utoipa::ToSchema;
use uuid::Uuid;

#[derive(Deserialize, ToSchema)]
pub struct Registration {
    pub members: BTreeMap<Uuid, String>,
}

#[derive(Deserialize, ToSchema)]
pub struct Call {
    pub caller: Uuid,
    pub timestamp: Option<DateTime<Utc>>,
    #[serde(flatten)]
    pub operation: Operation,
}

#[derive(Deserialize, ToSchema)]
#[serde(tag = "method", content = "params", rename_all = "snake_case")]
pub enum Operation {
    CreateChannel(CreateChannel),
    ListChannels(ChannelQuery),
    Post(Post),
    ListThreads(ThreadQuery),
    SearchPosts(PostQuery),
    ReadThread(ReadThread),
    ReadPost(ReadPost),
    SetSubscription(Subscription),
}

impl Operation {
    pub fn writes(&self) -> bool {
        matches!(
            self,
            Self::CreateChannel(_) | Self::Post(_) | Self::SetSubscription(_)
        )
    }
}

#[derive(Deserialize, ToSchema)]
pub struct PageRequest {
    pub cursor: Option<String>,
    #[schema(value_type = u32, minimum = 1)]
    pub limit: NonZeroU32,
}

#[derive(Deserialize, ToSchema)]
pub enum Direction {
    NewestFirst,
    OldestFirst,
}

impl Direction {
    pub fn newest(&self) -> bool {
        matches!(self, Self::NewestFirst)
    }
}

#[derive(Deserialize, ToSchema)]
pub enum SubscriptionChange {
    Subscribe,
    Unsubscribe,
}

impl SubscriptionChange {
    pub fn enabled(&self) -> bool {
        matches!(self, Self::Subscribe)
    }
}

#[derive(Deserialize, ToSchema)]
pub struct CreateChannel {
    pub channel_name: String,
    pub description: Option<String>,
    pub subscription: SubscriptionChange,
}

#[derive(Deserialize, ToSchema)]
pub struct ChannelQuery {
    pub query: Option<String>,
    pub direction: Direction,
    pub page: PageRequest,
}

#[derive(Deserialize, Serialize, ToSchema)]
pub enum Destination {
    Channel(String),
    NewChannel(String),
    Thread(Uuid),
}

#[derive(Deserialize, Serialize, ToSchema)]
pub struct Post {
    pub request_id: String,
    pub destination: Destination,
    pub text: String,
    pub agents_to_notify: Vec<String>,
}

#[derive(Deserialize, ToSchema)]
#[serde(rename_all = "snake_case")]
pub enum ThreadSort {
    Created,
    Activity,
}

#[derive(Deserialize, ToSchema)]
pub struct ThreadQuery {
    pub channel_name: String,
    pub sort: ThreadSort,
    pub direction: Direction,
    pub page: PageRequest,
    #[schema(value_type = u32, minimum = 1)]
    pub max_chars_per_post: NonZeroU32,
}

#[derive(Deserialize, ToSchema)]
pub struct PostQuery {
    pub channel_name: Option<String>,
    pub query: Option<String>,
    pub after_message_id: Option<Uuid>,
    pub author: Option<String>,
    pub page: PageRequest,
    #[schema(value_type = u32, minimum = 1)]
    pub max_chars_per_post: NonZeroU32,
}

#[derive(Deserialize, ToSchema)]
pub struct ReadThread {
    pub thread_id: Uuid,
    pub page: PageRequest,
    #[schema(value_type = u32, minimum = 1)]
    pub max_chars_per_post: NonZeroU32,
}

#[derive(Deserialize, ToSchema)]
pub struct ReadPost {
    pub message_id: Uuid,
    pub offset_chars: u32,
    #[schema(value_type = u32, minimum = 1)]
    pub limit_chars: NonZeroU32,
}

#[derive(Deserialize, ToSchema)]
pub enum SubscriptionTarget {
    Channel(String),
    Thread(Uuid),
}

#[derive(Deserialize, ToSchema)]
pub struct Subscription {
    pub target: SubscriptionTarget,
    pub target_agent: Option<String>,
    pub change: SubscriptionChange,
}

#[derive(Clone, Serialize, ToSchema)]
pub struct PostMetadata {
    pub message_id: Uuid,
    pub channel_name: String,
    pub author: String,
    pub thread_id: Uuid,
    pub created_at: DateTime<Utc>,
}

#[derive(Clone, Serialize, ToSchema)]
pub struct PostPreview {
    #[serde(flatten)]
    pub metadata: PostMetadata,
    pub text_preview: String,
    pub n_chars: usize,
    pub truncated: bool,
}

#[derive(Serialize, ToSchema)]
pub struct PostContent {
    #[serde(flatten)]
    pub metadata: PostMetadata,
    pub text: String,
    pub n_chars: usize,
    pub next_offset_chars: usize,
}

#[derive(Serialize, ToSchema)]
pub struct ChannelSummary {
    pub channel_name: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub description: Option<String>,
    pub created_at: DateTime<Utc>,
    pub created_by: String,
    pub message_count: usize,
    pub last_message_id: Option<Uuid>,
}

#[derive(Serialize, ToSchema)]
pub struct ThreadSummary {
    pub thread_id: Uuid,
    pub root_post: PostPreview,
    pub reply_count: usize,
    pub last_activity_at: DateTime<Utc>,
    pub latest_reply: Option<PostPreview>,
}

#[derive(Serialize, ToSchema)]
pub struct Page<T> {
    pub n_returned: usize,
    pub has_more: bool,
    pub next_cursor: Option<String>,
    pub results: Vec<T>,
}

#[derive(Serialize, ToSchema)]
pub struct ThreadPage {
    pub root_post: PostPreview,
    #[serde(flatten)]
    pub replies: Page<PostPreview>,
}

#[derive(Serialize, ToSchema)]
pub struct SubscriptionState {
    pub channel_name: String,
    pub thread_id: Option<Uuid>,
    pub target_agent: String,
    pub enabled: bool,
    pub last_message_id: Option<Uuid>,
}

/// The call's method selects exactly one of these native response shapes.
#[derive(Serialize, ToSchema)]
#[serde(untagged)]
pub enum CallResponse {
    Channel(ChannelSummary),
    Channels(Page<ChannelSummary>),
    Post(PostMetadata),
    Threads(Page<ThreadSummary>),
    Posts(Page<PostPreview>),
    Thread(ThreadPage),
    Content(PostContent),
    Subscription(SubscriptionState),
}

#[derive(Deserialize, ToSchema)]
pub struct Watch {
    pub caller: Uuid,
    pub turn_id: String,
}

#[derive(Serialize, ToSchema)]
pub struct Notification {
    pub recipient: Uuid,
    pub turn_id: String,
    pub post: PostPreview,
}
