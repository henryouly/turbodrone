//! Surveillance drone core server binary (`DRONE_TYPE=sim` or `DRONE_TYPE=x69_lg`).

use std::env;
use std::net::{IpAddr, SocketAddr};
use std::path::PathBuf;

use drone_core::SafetyConfig;
use drone_x69::{
    DEFAULT_CONTROL_PORT, DEFAULT_DRONE_IP, DEFAULT_LEWEI_CONTROL_PORT, DEFAULT_LEWEI_DRONE_IP,
    DEFAULT_LEWEI_VIDEO_PORT, DEFAULT_RTSP_URL, X69WireFormat,
};
use server::{DroneBackendConfig, ServerConfig, SimVideoMode, spawn_server};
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
    let host: IpAddr = env::var("HTTP_HOST")
        .unwrap_or_else(|_| "127.0.0.1".to_string())
        .parse()
        .expect("invalid HTTP_HOST");
    let port: u16 = env::var("HTTP_PORT")
        .unwrap_or_else(|_| "8080".to_string())
        .parse()
        .expect("invalid HTTP_PORT");

    let backend = match drone_type.as_str() {
        "sim" => {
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
            DroneBackendConfig::Sim { video_mode }
        }
        "x69_lewei" => {
            let drone_ip: IpAddr = env::var("X69_DRONE_IP")
                .unwrap_or_else(|_| DEFAULT_LEWEI_DRONE_IP.to_string())
                .parse()
                .expect("invalid X69_DRONE_IP");
            let control_port: u16 = env::var("X69_CONTROL_PORT")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(DEFAULT_LEWEI_CONTROL_PORT);
            let video_port: u16 = env::var("X69_LEWEI_VIDEO_PORT")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(DEFAULT_LEWEI_VIDEO_PORT);
            if !drone_ip.is_loopback() && env::var("ALLOW_HARDWARE_X69").as_deref() != Ok("1") {
                eprintln!(
                    "REFUSED: DRONE_TYPE=x69_lewei targeting non-loopback {drone_ip}:{control_port} requires ALLOW_HARDWARE_X69=1"
                );
                std::process::exit(2);
            }
            let deobfuscate = env::var("LEWEI_DEOBFUSCATE").as_deref() != Ok("0");
            let prefer_vaapi = env::var("MEDIA_VAAPI").as_deref() != Ok("0");
            DroneBackendConfig::X69Lewei {
                control_addr: SocketAddr::new(drone_ip, control_port),
                video_addr: SocketAddr::new(drone_ip, video_port),
                deobfuscate,
                prefer_vaapi,
            }
        }
        "x69_lg" => {
            let drone_ip: IpAddr = env::var("X69_DRONE_IP")
                .unwrap_or_else(|_| DEFAULT_DRONE_IP.to_string())
                .parse()
                .expect("invalid X69_DRONE_IP");
            let control_port: u16 = env::var("X69_CONTROL_PORT")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(DEFAULT_CONTROL_PORT);
            if !drone_ip.is_loopback() && env::var("ALLOW_HARDWARE_X69").as_deref() != Ok("1") {
                eprintln!(
                    "REFUSED: DRONE_TYPE=x69_lg targeting non-loopback {drone_ip}:{control_port} requires ALLOW_HARDWARE_X69=1"
                );
                std::process::exit(2);
            }
            let wire_format = match env::var("X69_WIRE_FORMAT").as_deref() {
                Ok("raw20") => X69WireFormat::Raw20,
                _ => X69WireFormat::Wrapped28,
            };
            let rtsp_url =
                env::var("X69_RTSP_URL").unwrap_or_else(|_| DEFAULT_RTSP_URL.to_string());
            let prefer_vaapi = env::var("MEDIA_VAAPI").as_deref() != Ok("0");
            DroneBackendConfig::X69Lg {
                control_addr: SocketAddr::new(drone_ip, control_port),
                rtsp_url,
                prefer_vaapi,
                wire_format,
            }
        }
        other => {
            eprintln!("unsupported DRONE_TYPE='{other}' (expected 'sim', 'x69_lg', or 'x69_lewei')");
            std::process::exit(2);
        }
    };

    let static_dir = env::var("STATIC_DIR").ok().map(PathBuf::from);
    let config = ServerConfig {
        bind_addr: SocketAddr::new(host, port),
        backend,
        jpeg_quality: 80,
        static_dir,
        safety: SafetyConfig::default(),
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
