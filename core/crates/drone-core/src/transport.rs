//! Hardware-agnostic flight transport trait.

use async_trait::async_trait;
use thiserror::Error;

use crate::control::FlightCommand;

/// Errors returned by a [`FlightTransport`] implementation.
#[derive(Debug, Error)]
pub enum TransportError {
    /// Command sent while the transport is not connected.
    #[error("flight transport is not connected")]
    NotConnected,
    /// Underlying network or simulator I/O error.
    #[error("transport I/O error: {0}")]
    Io(#[from] std::io::Error),
    /// Transport-specific failure.
    #[error("transport error: {0}")]
    Other(String),
}

/// Abstraction over a drone control link (e.g., `drone-sim` or Loiley X69 `drone-x69`).
#[async_trait]
pub trait FlightTransport: Send + Sync {
    /// Human-readable transport identifier (e.g., `"sim"` or `"x69_lg"`).
    fn name(&self) -> &'static str;

    /// Initializes the control link (e.g., binds UDP sockets / starts keepalive).
    async fn connect(&mut self) -> Result<(), TransportError>;

    /// Sends a single control command tick to the drone.
    async fn send_command(&self, command: &FlightCommand) -> Result<(), TransportError>;

    /// Cleanly tears down the control link and stops background tasks.
    async fn disconnect(&mut self) -> Result<(), TransportError>;

    /// Returns `true` when the transport is ready to accept commands.
    fn is_connected(&self) -> bool;
}
