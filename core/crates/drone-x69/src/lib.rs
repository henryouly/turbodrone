//! Loiley X69 (`x69_lg`) hardware UDP RC transport and packet protocol.

pub mod protocol;
pub mod transport;

pub use protocol::{
    CONTROL_WRAPPER_MAGIC, D1_KEEPALIVE, DEFAULT_CONTROL_PORT, DEFAULT_DRONE_IP, DEFAULT_RTSP_URL,
    END_MARKER, PAYLOAD_LEN, START_MARKER, X69FlagConfig, build_control_packet,
    build_control_payload, normalized_axis_to_byte, wrap_control_payload, xor_checksum,
};
pub use transport::{X69LgTransport, X69TransportConfig};
