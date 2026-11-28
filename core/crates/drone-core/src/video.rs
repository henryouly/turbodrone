//! Hardware-agnostic video source trait and frame container.

use async_trait::async_trait;
use bytes::Bytes;
use serde::{Deserialize, Serialize};
use thiserror::Error;

/// Encoded or raw pixel format carried by a [`VideoFrame`].
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PixelFormat {
    /// Packed 8-bit RGB (`width * height * 3` bytes).
    Rgb24,
    /// Complete JPEG image payload (starts with `0xFF 0xD8`, ends with `0xFF 0xD9`).
    Jpeg,
    /// Raw compressed HEVC (H.265) access unit.
    Hevc,
}

/// A single video frame emitted by a [`VideoSource`].
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct VideoFrame {
    /// Monotonically increasing frame identifier used to synchronize overlays.
    pub frame_id: u64,
    /// Capture timestamp in milliseconds since Unix epoch (or simulator epoch).
    pub timestamp_ms: i64,
    /// Frame width in pixels.
    pub width: u32,
    /// Frame height in pixels.
    pub height: u32,
    /// Payload encoding.
    pub format: PixelFormat,
    /// Frame payload bytes.
    pub data: Bytes,
    /// `true` for IDR keyframes (and always `true` for intra-only formats like `Rgb24`/`Jpeg`).
    pub is_keyframe: bool,
}

/// Errors returned by a [`VideoSource`] implementation.
#[derive(Debug, Error)]
pub enum VideoError {
    /// Attempted to pull a frame before [`VideoSource::start`] was called.
    #[error("video source is not started")]
    NotStarted,
    /// Finite source (e.g., non-looping fixture) reached end of stream.
    #[error("video stream ended")]
    EndOfStream,
    /// Network or device link dropped.
    #[error("video source disconnected: {0}")]
    Disconnected(String),
    /// Frame decoding or encoding failure.
    #[error("video codec error: {0}")]
    Codec(String),
    /// Underlying I/O error.
    #[error("video I/O error: {0}")]
    Io(#[from] std::io::Error),
}

/// Abstraction over a drone video feed (e.g., `drone-sim` or `retina` H.265 RTSP).
#[async_trait]
pub trait VideoSource: Send + Sync {
    /// Starts capturing or connecting to the video stream.
    async fn start(&mut self) -> Result<(), VideoError>;

    /// Waits for and returns the next available [`VideoFrame`].
    async fn next_frame(&mut self) -> Result<VideoFrame, VideoError>;

    /// Stops capture and releases resources.
    async fn stop(&mut self) -> Result<(), VideoError>;

    /// Returns `true` while the source is actively running.
    fn is_running(&self) -> bool;
}
