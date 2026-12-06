//! Async UDP transport for the Loiley X69 (`x69_lg`) with 25 Hz RC TX and 1 Hz `D1` keepalive.

use std::net::{IpAddr, Ipv4Addr, SocketAddr};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use async_trait::async_trait;
use drone_core::{ControlFlags, FlightCommand, FlightTransport, TransportError};
use tokio::net::UdpSocket;
use tokio::sync::watch;
use tokio::task::JoinHandle;
use tokio::time::MissedTickBehavior;
use tracing::{debug, warn};

use crate::protocol::{
    D1_KEEPALIVE, DEFAULT_CONTROL_PORT, DEFAULT_LEWEI_CONTROL_PORT, X69FlagConfig, X69WireFormat,
    encode_wire_packet,
};

/// Configuration for [`X69LgTransport`].
#[derive(Debug, Clone)]
pub struct X69TransportConfig {
    /// Drone UDP endpoint (`172.16.11.1:23458` for `Wrapped28`, `192.168.0.1:50000` for `Raw20`).
    pub target_addr: SocketAddr,
    /// Local UDP bind address (default `0.0.0.0:0`).
    pub bind_addr: SocketAddr,
    /// RC transmit interval (default `40 ms` = `25 Hz`).
    pub rc_interval: Duration,
    /// `D1` keepalive interval (default `1000 ms` = `1 Hz`; unused for `X69WireFormat::Raw20`).
    pub keepalive_interval: Duration,
    /// UDP wire framing (`Wrapped28` for `x69_lg`, `Raw20` for Lewei `x69_lewei`).
    pub wire_format: X69WireFormat,
    /// Configurable primary/secondary flag bitmasks.
    pub flags: X69FlagConfig,
}

impl Default for X69TransportConfig {
    fn default() -> Self {
        Self {
            target_addr: SocketAddr::new(
                IpAddr::V4(Ipv4Addr::new(172, 16, 11, 1)),
                DEFAULT_CONTROL_PORT,
            ),
            bind_addr: SocketAddr::new(IpAddr::V4(Ipv4Addr::UNSPECIFIED), 0),
            rc_interval: Duration::from_millis(40),
            keepalive_interval: Duration::from_secs(1),
            wire_format: X69WireFormat::Wrapped28,
            flags: X69FlagConfig::default(),
        }
    }
}

impl X69TransportConfig {
    /// Default configuration for Lewei-based Loiley X69 drones (`192.168.0.1:50000`, raw 20-byte RC).
    pub fn lewei_default() -> Self {
        Self {
            target_addr: SocketAddr::new(
                IpAddr::V4(Ipv4Addr::new(192, 168, 0, 1)),
                DEFAULT_LEWEI_CONTROL_PORT,
            ),
            wire_format: X69WireFormat::Raw20,
            ..Self::default()
        }
    }
}

/// Loiley X69 UDP [`FlightTransport`] maintaining deterministic 25 Hz RC TX + 1 Hz `D1` keepalive.
pub struct X69LgTransport {
    config: X69TransportConfig,
    connected: Arc<AtomicBool>,
    latest_cmd: Arc<Mutex<FlightCommand>>,
    socket: Option<Arc<UdpSocket>>,
    shutdown_tx: Option<watch::Sender<bool>>,
    tasks: Vec<JoinHandle<()>>,
}

impl X69LgTransport {
    /// Creates a new disconnected X69 UDP transport.
    pub fn new(config: X69TransportConfig) -> Self {
        Self {
            config,
            connected: Arc::new(AtomicBool::new(false)),
            latest_cmd: Arc::new(Mutex::new(FlightCommand::neutral())),
            socket: None,
            shutdown_tx: None,
            tasks: Vec::new(),
        }
    }
}

#[async_trait]
impl FlightTransport for X69LgTransport {
    fn name(&self) -> &'static str {
        match self.config.wire_format {
            X69WireFormat::Wrapped28 => "x69_lg",
            X69WireFormat::Raw20 => "x69_lewei",
        }
    }

    async fn connect(&mut self) -> Result<(), TransportError> {
        if self.is_connected() {
            return Ok(());
        }

        let socket = Arc::new(UdpSocket::bind(self.config.bind_addr).await?);
        let (shutdown_tx, shutdown_rx) = watch::channel(false);

        // 1. 25 Hz RC transmit task.
        let rc_sock = Arc::clone(&socket);
        let rc_target = self.config.target_addr;
        let rc_cmd = Arc::clone(&self.latest_cmd);
        let rc_flags = self.config.flags;
        let rc_wire_format = self.config.wire_format;
        let rc_period = self.config.rc_interval.max(Duration::from_millis(1));
        let mut rc_shutdown = shutdown_rx.clone();
        let rc_task = tokio::spawn(async move {
            let mut interval = tokio::time::interval(rc_period);
            interval.set_missed_tick_behavior(MissedTickBehavior::Skip);
            let mut wire_buf = [0_u8; 28];
            loop {
                tokio::select! {
                    changed = rc_shutdown.changed() => {
                        if changed.is_err() || *rc_shutdown.borrow() {
                            break;
                        }
                    }
                    _ = interval.tick() => {
                        let cmd = {
                            let mut guard = rc_cmd.lock().expect("x69 latest_cmd mutex poisoned");
                            let snapshot = *guard;
                            // Clear one-shot flags after consuming them for one packet.
                            guard.flags = ControlFlags::default();
                            snapshot
                        };
                        let packet = encode_wire_packet(&cmd, rc_flags, rc_wire_format, &mut wire_buf);
                        if let Err(err) = rc_sock.send_to(packet, rc_target).await {
                            warn!("x69 RC UDP send failed: {err}");
                        }
                    }
                }
            }
        });

        let mut tasks = vec![rc_task];

        // 2. 1 Hz D1 keepalive task (only used by native-socket Wrapped28 firmware).
        if self.config.wire_format == X69WireFormat::Wrapped28 {
            let ka_sock = Arc::clone(&socket);
            let ka_target = self.config.target_addr;
            let ka_period = self
                .config
                .keepalive_interval
                .max(Duration::from_millis(50));
            let mut ka_shutdown = shutdown_rx;
            let ka_task = tokio::spawn(async move {
                let mut interval = tokio::time::interval(ka_period);
                interval.set_missed_tick_behavior(MissedTickBehavior::Skip);
                loop {
                    tokio::select! {
                        changed = ka_shutdown.changed() => {
                            if changed.is_err() || *ka_shutdown.borrow() {
                                break;
                            }
                        }
                        _ = interval.tick() => {
                            if let Err(err) = ka_sock.send_to(&D1_KEEPALIVE, ka_target).await {
                                warn!("x69 D1 keepalive UDP send failed: {err}");
                            } else {
                                debug!("sent x69 D1 keepalive to {ka_target}");
                            }
                        }
                    }
                }
            });
            tasks.push(ka_task);
        }

        self.socket = Some(socket);
        self.shutdown_tx = Some(shutdown_tx);
        self.tasks = tasks;
        self.connected.store(true, Ordering::SeqCst);
        Ok(())
    }

    async fn send_command(&self, command: &FlightCommand) -> Result<(), TransportError> {
        if !self.is_connected() {
            return Err(TransportError::NotConnected);
        }

        // Preserve any pending one-shot flags until the 25 Hz TX task consumes them.
        {
            let mut guard = self
                .latest_cmd
                .lock()
                .expect("x69 latest_cmd mutex poisoned");
            let merged_flags = ControlFlags {
                takeoff: guard.flags.takeoff || command.flags.takeoff,
                land: guard.flags.land || command.flags.land,
                emergency_stop: guard.flags.emergency_stop || command.flags.emergency_stop,
                calibrate: guard.flags.calibrate || command.flags.calibrate,
            };
            *guard = FlightCommand {
                axes: command.axes,
                speed_tier: command.speed_tier,
                camera_tilt: command.camera_tilt,
                flags: merged_flags,
            };
        }

        // Emergency stop bypasses the 40 ms timer and transmits immediately over UDP.
        if command.flags.emergency_stop
            && let Some(sock) = &self.socket
        {
            let mut wire_buf = [0_u8; 28];
            let packet = encode_wire_packet(
                command,
                self.config.flags,
                self.config.wire_format,
                &mut wire_buf,
            );
            sock.send_to(packet, self.config.target_addr).await?;
        }

        Ok(())
    }

    async fn disconnect(&mut self) -> Result<(), TransportError> {
        self.connected.store(false, Ordering::SeqCst);
        if let Some(tx) = self.shutdown_tx.take() {
            let _ = tx.send(true);
        }
        for task in self.tasks.drain(..) {
            let _ = task.await;
        }
        self.socket = None;
        Ok(())
    }

    fn is_connected(&self) -> bool {
        self.connected.load(Ordering::SeqCst)
    }
}

impl Drop for X69LgTransport {
    fn drop(&mut self) {
        if let Some(tx) = self.shutdown_tx.take() {
            let _ = tx.send(true);
        }
    }
}
