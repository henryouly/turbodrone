//! Pure-Rust video ingest (`retina` RTSP/TCP H.265 and Lewei `lewei_cmd` TCP H.264)
//! and on-demand `media-ffi` decoding.

pub mod annexb;
pub mod lewei;
pub mod lewei_wire;
pub mod rtsp;

pub use lewei::{H264Packet, LeweiH264Ingest, LeweiH264VideoSource, LeweiIngestConfig};
pub use rtsp::{HevcPacket, HevcVideoSource, RtspHevcIngest, RtspIngestConfig};
