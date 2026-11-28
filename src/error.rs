use axum::{
    Json,
    http::StatusCode,
    response::{IntoResponse, Response},
};
use serde::Serialize;
use utoipa::ToSchema;

#[derive(Debug, thiserror::Error)]
pub enum Error {
    #[error("{0}")]
    Invalid(String),
    #[error("credential is missing or invalid")]
    Unauthorized,
    #[error("caller is not a member of this board")]
    Forbidden,
    #[error("board or record does not exist")]
    NotFound,
    #[error("request body exceeds the limit")]
    TooLarge,
    #[error("database operation failed")]
    Database(#[from] sqlx::Error),
    #[error("internal operation failed")]
    Internal,
}

pub type Result<T> = std::result::Result<T, Error>;

#[derive(Serialize, ToSchema)]
pub struct Failure {
    pub code: String,
    pub message: String,
}

impl IntoResponse for Error {
    fn into_response(self) -> Response {
        let (status, code) = match &self {
            Self::Invalid(_) => (StatusCode::BAD_REQUEST, "invalid_request"),
            Self::Unauthorized => (StatusCode::UNAUTHORIZED, "unauthorized"),
            Self::Forbidden => (StatusCode::FORBIDDEN, "permission_denied"),
            Self::NotFound => (StatusCode::NOT_FOUND, "not_found"),
            Self::TooLarge => (StatusCode::PAYLOAD_TOO_LARGE, "invalid_request"),
            Self::Database(_) => (StatusCode::SERVICE_UNAVAILABLE, "database_unavailable"),
            Self::Internal => (StatusCode::INTERNAL_SERVER_ERROR, "internal_error"),
        };
        // SQL errors may contain submitted content or connection credentials.
        // Log only the category; never return underlying errors to clients.
        if status.is_server_error() {
            tracing::error!(code, "request failed");
        }
        (
            status,
            Json(Failure {
                code: code.into(),
                message: self.to_string(),
            }),
        )
            .into_response()
    }
}

pub fn invalid(message: impl Into<String>) -> Error {
    Error::Invalid(message.into())
}
