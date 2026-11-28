mod api;
mod db;
mod error;
mod model;
mod query;
mod write;

use anyhow::{Context, Result, bail};
use sqlx::postgres::{PgConnectOptions, PgPoolOptions};
use std::{str::FromStr, time::Duration};

pub static MIGRATIONS: sqlx::migrate::Migrator = sqlx::migrate!();

#[tokio::main]
async fn main() -> std::process::ExitCode {
    tracing_subscriber::fmt()
        .with_env_filter(tracing_subscriber::EnvFilter::from_default_env())
        .with_writer(std::io::stderr)
        .init();
    match run().await {
        Ok(()) => std::process::ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("{error:#}");
            std::process::ExitCode::FAILURE
        }
    }
}

async fn run() -> Result<()> {
    let arguments: Vec<_> = std::env::args().skip(1).collect();
    let command = match arguments.as_slice() {
        [] => "serve",
        [command] => command.as_str(),
        _ => bail!("usage: pigeon [serve|migrate|openapi]"),
    };
    if command == "openapi" {
        println!("{}", api::openapi()?);
        return Ok(());
    }
    if !matches!(command, "serve" | "migrate") {
        bail!("usage: pigeon [serve|migrate|openapi]");
    }
    let url = std::env::var("DATABASE_URL").context("DATABASE_URL is required")?;
    if !url.starts_with("postgres://") && !url.starts_with("postgresql://") {
        bail!("DATABASE_URL must be a PostgreSQL connection URL");
    }
    let options =
        PgConnectOptions::from_str(&url).map_err(|_| anyhow::anyhow!("DATABASE_URL is invalid"))?;
    let pool = PgPoolOptions::new()
        .max_connections(20)
        .acquire_timeout(Duration::from_secs(3))
        .connect_with(options)
        .await
        .map_err(|_| {
            anyhow::anyhow!(
                "cannot connect to PostgreSQL; check DATABASE_URL and database availability"
            )
        })?;
    // SQLx serializes migrators with a PostgreSQL advisory lock and validates
    // every applied checksum/version before applying new transactional migrations.
    MIGRATIONS
        .run(&pool)
        .await
        .context("database migration failed")?;
    if command == "migrate" {
        return Ok(());
    }
    let admin = std::env::var("PIGEON_ADMIN_TOKEN").context("PIGEON_ADMIN_TOKEN is required")?;
    if !(32..=4096).contains(&admin.len()) || !admin.bytes().all(|byte| byte.is_ascii_graphic()) {
        bail!("PIGEON_ADMIN_TOKEN must contain 32–4096 printable ASCII bytes without whitespace");
    }
    let address = std::env::var("PIGEON_LISTEN").unwrap_or_else(|_| "0.0.0.0:8080".into());
    let listener = tokio::net::TcpListener::bind(address)
        .await
        .context("cannot bind PIGEON_LISTEN")?;
    axum::serve(listener, api::router(pool, admin))
        .with_graceful_shutdown(shutdown())
        .await
        .context("HTTP server failed")?;
    Ok(())
}

async fn shutdown() {
    #[cfg(unix)]
    let terminate = async {
        match tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate()) {
            Ok(mut signal) => {
                signal.recv().await;
            }
            Err(_) => std::future::pending::<()>().await,
        }
    };
    #[cfg(not(unix))]
    let terminate = std::future::pending::<()>();
    tokio::select! {
        _ = tokio::signal::ctrl_c() => {},
        _ = terminate => {},
    }
}
