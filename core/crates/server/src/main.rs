//! Surveillance drone core server binary (`DRONE_TYPE=sim`).

use std::env;
use std::net::{IpAddr, SocketAddr};
use std::path::PathBuf;

use server::{ServerConfig, SimVideoMode, spawn_server};
use tracing::info;
use tracing_subscriber::EnvFilter;

#[tokio::main]
async fn main() {
    tracing_subscriber::fmt()
        .with_env_filter(
            EnvFilter::try_from_default_env().unwrap_or_else(|_| EnvFilter::new("info")),
        )
        .init();

    let drone_type = env::var("DRONE_TYPE").unwrap_or_else(|_| "sim".to_string());
    if drone_type != "sim" {
        eprintln!(
            "unsupported DRONE_TYPE='{drone_type}' in Phase 1 (only 'sim' is implemented; hardware 'x69_lg' lands in Phase 2)"
        );
        std::process::exit(2);
    }

    let host: IpAddr = env::var("HTTP_HOST")
        .unwrap_or_else(|_| "127.0.0.1".to_string())
        .parse()
        .expect("invalid HTTP_HOST");
    let port: u16 = env::var("HTTP_PORT")
        .unwrap_or_else(|_| "8080".to_string())
        .parse()
        .expect("invalid HTTP_PORT");

    let sim_mode = env::var("SIM_VIDEO_MODE").unwrap_or_else(|_| "synthetic".to_string());
    let width: u32 = env::var("SIM_WIDTH")
        .ok()
        .and_then(|v| v.parse().ok())
        .unwrap_or(1280);
    let height: u32 = env::var("SIM_HEIGHT")
        .ok()
        .and_then(|v| v.parse().ok())
        .unwrap_or(720);
    let fps: u32 = env::var("SIM_FPS")
        .ok()
        .and_then(|v| v.parse().ok())
        .unwrap_or(30);

    let video_mode = match sim_mode.as_str() {
        "mp4" => {
            let path = PathBuf::from(
                env::var("SIM_MP4_PATH")
                    .unwrap_or_else(|_| "tests/fixtures/sim_test_10s.mp4".to_string()),
            );
            SimVideoMode::Mp4 {
                path,
                width,
                height,
                fps,
            }
        }
        "webcam" => {
            let device =
                env::var("SIM_WEBCAM_DEVICE").unwrap_or_else(|_| "/dev/video0".to_string());
            SimVideoMode::Webcam {
                device,
                width,
                height,
                fps,
            }
        }
        _ => SimVideoMode::Synthetic { width, height, fps },
    };

    let static_dir = env::var("STATIC_DIR").ok().map(PathBuf::from);
    let config = ServerConfig {
        bind_addr: SocketAddr::new(host, port),
        video_mode,
        jpeg_quality: 80,
        static_dir,
    };

    let handle = spawn_server(config).await.expect("failed to start server");
    info!("server ready at http://{}", handle.addr);

    shutdown_signal().await;
    info!("shutting down server...");
    handle.shutdown().await;
}

async fn shutdown_signal() {
    let ctrl_c = async {
        let _ = tokio::signal::ctrl_c().await;
    };

    #[cfg(unix)]
    let terminate = async {
        if let Ok(mut sig) =
            tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())
        {
            sig.recv().await;
        }
    };

    #[cfg(not(unix))]
    let terminate = std::future::pending::<()>();

    tokio::select! {
        () = ctrl_c => {},
        () = terminate => {},
    }
}
