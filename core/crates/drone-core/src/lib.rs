//! Core hardware-agnostic drone control models and traits.

pub mod control;
pub mod safety;
pub mod transport;
pub mod video;

pub use control::{
    CameraTiltState, ControlFlags, FlightCommand, InvalidControlValue, SpeedTier, StickAxes,
    apply_deadzone, clamp_axis, sanitize_axis,
};
pub use safety::{SafetyAction, SafetyConfig, SafetyStatus, SafetyWatchdog, WatchdogWarning};
pub use transport::{FlightTransport, TransportError};
pub use video::{PixelFormat, VideoError, VideoFrame, VideoSource};

#[cfg(test)]
mod tests {
    use std::sync::atomic::{AtomicBool, Ordering};

    use async_trait::async_trait;
    use bytes::Bytes;

    use super::*;

    struct StubTransport {
        connected: AtomicBool,
    }

    #[async_trait]
    impl FlightTransport for StubTransport {
        fn name(&self) -> &'static str {
            "stub"
        }

        async fn connect(&mut self) -> Result<(), TransportError> {
            self.connected.store(true, Ordering::SeqCst);
            Ok(())
        }

        async fn send_command(&self, _command: &FlightCommand) -> Result<(), TransportError> {
            if !self.is_connected() {
                return Err(TransportError::NotConnected);
            }
            Ok(())
        }

        async fn disconnect(&mut self) -> Result<(), TransportError> {
            self.connected.store(false, Ordering::SeqCst);
            Ok(())
        }

        fn is_connected(&self) -> bool {
            self.connected.load(Ordering::SeqCst)
        }
    }

    struct StubVideoSource {
        running: bool,
        next_id: u64,
    }

    #[async_trait]
    impl VideoSource for StubVideoSource {
        async fn start(&mut self) -> Result<(), VideoError> {
            self.running = true;
            Ok(())
        }

        async fn next_frame(&mut self) -> Result<VideoFrame, VideoError> {
            if !self.running {
                return Err(VideoError::NotStarted);
            }
            self.next_id += 1;
            Ok(VideoFrame {
                frame_id: self.next_id,
                timestamp_ms: 1_000,
                width: 1280,
                height: 720,
                format: PixelFormat::Jpeg,
                data: Bytes::from_static(&[0xFF, 0xD8, 0xFF, 0xD9]),
                is_keyframe: true,
            })
        }

        async fn stop(&mut self) -> Result<(), VideoError> {
            self.running = false;
            Ok(())
        }

        fn is_running(&self) -> bool {
            self.running
        }
    }

    #[tokio::test]
    async fn flight_transport_trait_is_object_safe() {
        let mut transport: Box<dyn FlightTransport> = Box::new(StubTransport {
            connected: AtomicBool::new(false),
        });
        assert_eq!(transport.name(), "stub");
        assert!(!transport.is_connected());
        assert!(matches!(
            transport.send_command(&FlightCommand::neutral()).await,
            Err(TransportError::NotConnected)
        ));

        transport.connect().await.expect("connect succeeds");
        assert!(transport.is_connected());
        transport
            .send_command(&FlightCommand::neutral())
            .await
            .expect("send succeeds while connected");

        transport.disconnect().await.expect("disconnect succeeds");
        assert!(!transport.is_connected());
    }

    #[tokio::test]
    async fn video_source_trait_is_object_safe() {
        let mut source: Box<dyn VideoSource> = Box::new(StubVideoSource {
            running: false,
            next_id: 0,
        });
        assert!(!source.is_running());
        assert!(matches!(
            source.next_frame().await,
            Err(VideoError::NotStarted)
        ));

        source.start().await.expect("start succeeds");
        assert!(source.is_running());
        let f1 = source.next_frame().await.expect("frame 1");
        let f2 = source.next_frame().await.expect("frame 2");
        assert_eq!(f1.frame_id, 1);
        assert_eq!(f2.frame_id, 2);
        assert_eq!(f1.format, PixelFormat::Jpeg);

        source.stop().await.expect("stop succeeds");
        assert!(!source.is_running());
    }
}
