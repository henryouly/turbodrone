//! Pure-Rust RTSP/TCP H.265 ingest (`retina`) and on-demand `media-ffi` decoding.

pub mod annexb;
pub mod rtsp;

pub use rtsp::{HevcPacket, HevcVideoSource, RtspHevcIngest, RtspIngestConfig};
