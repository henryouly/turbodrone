//! Simulated video sources: MP4 file replay, V4L2 webcam capture, and synthetic RGB test pattern.

use std::path::PathBuf;
use std::process::Stdio;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use async_trait::async_trait;
use bytes::Bytes;
use drone_core::{PixelFormat, VideoError, VideoFrame, VideoSource};
use tokio::io::AsyncReadExt;
use tokio::process::{Child, ChildStdout, Command};
use tokio::time::{Interval, MissedTickBehavior};

fn now_epoch_ms() -> i64 {
    let dur = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default();
    i64::try_from(dur.as_millis()).unwrap_or(i64::MAX)
}

/// Configuration for [`Mp4VideoSource`].
#[derive(Debug, Clone)]
pub struct Mp4VideoConfig {
    /// Path to the MP4 video fixture.
    pub path: PathBuf,
    /// Output width in pixels (scaled by `FFmpeg`).
    pub width: u32,
    /// Output height in pixels (scaled by `FFmpeg`).
    pub height: u32,
    /// Target frames per second.
    pub fps: u32,
    /// Loop the MP4 infinitely when true; return [`VideoError::EndOfStream`] at EOF when false.
    pub loop_playback: bool,
    /// Pace frame delivery to `fps` in real time when true; decode as fast as possible when false.
    pub realtime_pacing: bool,
}

impl Mp4VideoConfig {
    /// Standard 720p 30 FPS looping simulator configuration.
    pub fn looping_720p(path: impl Into<PathBuf>) -> Self {
        Self {
            path: path.into(),
            width: 1280,
            height: 720,
            fps: 30,
            loop_playback: true,
            realtime_pacing: true,
        }
    }
}

/// [`VideoSource`] decoding frames from a local MP4 file via `ffmpeg` raw RGB24 pipe.
pub struct Mp4VideoSource {
    config: Mp4VideoConfig,
    child: Option<Child>,
    stdout: Option<ChildStdout>,
    pacer: Option<Interval>,
    frame_id: u64,
    running: bool,
}

impl Mp4VideoSource {
    /// Creates a new stopped MP4 video source.
    pub fn new(config: Mp4VideoConfig) -> Self {
        Self {
            config,
            child: None,
            stdout: None,
            pacer: None,
            frame_id: 0,
            running: false,
        }
    }

    fn frame_byte_len(&self) -> usize {
        (self.config.width as usize)
            .saturating_mul(self.config.height as usize)
            .saturating_mul(3)
    }
}

#[async_trait]
impl VideoSource for Mp4VideoSource {
    async fn start(&mut self) -> Result<(), VideoError> {
        if self.running {
            return Ok(());
        }
        if self.config.width == 0 || self.config.height == 0 {
            return Err(VideoError::Codec(
                "invalid video dimensions: width and height must be > 0".into(),
            ));
        }
        if !self.config.path.exists() {
            return Err(VideoError::Io(std::io::Error::new(
                std::io::ErrorKind::NotFound,
                format!("MP4 fixture not found: {}", self.config.path.display()),
            )));
        }

        let mut cmd = Command::new("ffmpeg");
        cmd.kill_on_drop(true)
            .stdin(Stdio::null())
            .stderr(Stdio::null())
            .stdout(Stdio::piped())
            .arg("-nostdin")
            .arg("-loglevel")
            .arg("error");

        if self.config.loop_playback {
            cmd.arg("-stream_loop").arg("-1");
        }

        let vf = format!(
            "fps={},scale={}:{}",
            self.config.fps.max(1),
            self.config.width,
            self.config.height
        );
        cmd.arg("-i")
            .arg(&self.config.path)
            .arg("-vf")
            .arg(vf)
            .arg("-f")
            .arg("rawvideo")
            .arg("-pix_fmt")
            .arg("rgb24")
            .arg("pipe:1");

        let mut child = cmd.spawn()?;
        let stdout = child
            .stdout
            .take()
            .ok_or_else(|| VideoError::Codec("failed to capture ffmpeg stdout".into()))?;

        if self.config.realtime_pacing {
            let period_us = (1_000_000_u64 / u64::from(self.config.fps.max(1))).max(1);
            let mut interval = tokio::time::interval(Duration::from_micros(period_us));
            interval.set_missed_tick_behavior(MissedTickBehavior::Skip);
            self.pacer = Some(interval);
        } else {
            self.pacer = None;
        }

        self.child = Some(child);
        self.stdout = Some(stdout);
        self.running = true;
        Ok(())
    }

    async fn next_frame(&mut self) -> Result<VideoFrame, VideoError> {
        if !self.running {
            return Err(VideoError::NotStarted);
        }

        if let Some(pacer) = &mut self.pacer {
            pacer.tick().await;
        }

        let expected = self.frame_byte_len();
        let mut buf = vec![0_u8; expected];
        let stdout = self.stdout.as_mut().ok_or(VideoError::NotStarted)?;

        match stdout.read_exact(&mut buf).await {
            Ok(_) => {
                self.frame_id = self.frame_id.saturating_add(1);
                Ok(VideoFrame {
                    frame_id: self.frame_id,
                    timestamp_ms: now_epoch_ms(),
                    width: self.config.width,
                    height: self.config.height,
                    format: PixelFormat::Rgb24,
                    data: Bytes::from(buf),
                    is_keyframe: true,
                })
            }
            Err(err) if err.kind() == std::io::ErrorKind::UnexpectedEof => {
                self.running = false;
                Err(VideoError::EndOfStream)
            }
            Err(err) => {
                self.running = false;
                Err(VideoError::Io(err))
            }
        }
    }

    async fn stop(&mut self) -> Result<(), VideoError> {
        self.running = false;
        self.stdout = None;
        self.pacer = None;
        if let Some(mut child) = self.child.take() {
            let _ = child.kill().await;
            let _ = child.wait().await;
        }
        Ok(())
    }

    fn is_running(&self) -> bool {
        self.running
    }
}

/// Configuration for [`WebcamVideoSource`] (Linux V4L2).
#[derive(Debug, Clone)]
pub struct WebcamVideoConfig {
    /// Device path, e.g. `/dev/video0`.
    pub device: String,
    pub width: u32,
    pub height: u32,
    pub fps: u32,
}

impl Default for WebcamVideoConfig {
    fn default() -> Self {
        Self {
            device: "/dev/video0".to_string(),
            width: 1280,
            height: 720,
            fps: 30,
        }
    }
}

/// [`VideoSource`] capturing RGB24 frames from a local Linux V4L2 webcam via `ffmpeg`.
pub struct WebcamVideoSource {
    config: WebcamVideoConfig,
    child: Option<Child>,
    stdout: Option<ChildStdout>,
    frame_id: u64,
    running: bool,
}

impl WebcamVideoSource {
    /// Creates a new stopped V4L2 webcam video source.
    pub fn new(config: WebcamVideoConfig) -> Self {
        Self {
            config,
            child: None,
            stdout: None,
            frame_id: 0,
            running: false,
        }
    }
}

#[async_trait]
impl VideoSource for WebcamVideoSource {
    async fn start(&mut self) -> Result<(), VideoError> {
        if self.running {
            return Ok(());
        }
        if self.config.width == 0 || self.config.height == 0 {
            return Err(VideoError::Codec(
                "invalid webcam dimensions: width and height must be > 0".into(),
            ));
        }
        let size = format!("{}x{}", self.config.width, self.config.height);
        let mut child = Command::new("ffmpeg")
            .kill_on_drop(true)
            .stdin(Stdio::null())
            .stderr(Stdio::null())
            .stdout(Stdio::piped())
            .args([
                "-nostdin",
                "-loglevel",
                "error",
                "-f",
                "v4l2",
                "-framerate",
                &self.config.fps.max(1).to_string(),
                "-video_size",
                &size,
                "-i",
                &self.config.device,
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgb24",
                "pipe:1",
            ])
            .spawn()?;

        self.stdout = child.stdout.take();
        self.child = Some(child);
        self.running = true;
        Ok(())
    }

    async fn next_frame(&mut self) -> Result<VideoFrame, VideoError> {
        if !self.running {
            return Err(VideoError::NotStarted);
        }
        let expected = (self.config.width as usize)
            .saturating_mul(self.config.height as usize)
            .saturating_mul(3);
        let mut buf = vec![0_u8; expected];
        let stdout = self.stdout.as_mut().ok_or(VideoError::NotStarted)?;
        match stdout.read_exact(&mut buf).await {
            Ok(_) => {
                self.frame_id = self.frame_id.saturating_add(1);
                Ok(VideoFrame {
                    frame_id: self.frame_id,
                    timestamp_ms: now_epoch_ms(),
                    width: self.config.width,
                    height: self.config.height,
                    format: PixelFormat::Rgb24,
                    data: Bytes::from(buf),
                    is_keyframe: true,
                })
            }
            Err(err) => {
                self.running = false;
                Err(VideoError::Disconnected(err.to_string()))
            }
        }
    }

    async fn stop(&mut self) -> Result<(), VideoError> {
        self.running = false;
        self.stdout = None;
        if let Some(mut child) = self.child.take() {
            let _ = child.kill().await;
            let _ = child.wait().await;
        }
        Ok(())
    }

    fn is_running(&self) -> bool {
        self.running
    }
}

/// Pure-Rust animated RGB24 test-pattern [`VideoSource`] requiring zero external files or devices.
pub struct SyntheticVideoSource {
    width: u32,
    height: u32,
    fps: u32,
    frame_id: u64,
    pacer: Option<Interval>,
    running: bool,
}

impl SyntheticVideoSource {
    /// Creates a new stopped synthetic RGB24 source.
    pub fn new(width: u32, height: u32, fps: u32) -> Self {
        Self {
            width: width.max(16),
            height: height.max(16),
            fps: fps.max(1),
            frame_id: 0,
            pacer: None,
            running: false,
        }
    }
}

#[async_trait]
impl VideoSource for SyntheticVideoSource {
    async fn start(&mut self) -> Result<(), VideoError> {
        if self.running {
            return Ok(());
        }
        let period_us = (1_000_000_u64 / u64::from(self.fps.max(1))).max(1);
        let mut interval = tokio::time::interval(Duration::from_micros(period_us));
        interval.set_missed_tick_behavior(MissedTickBehavior::Skip);
        self.pacer = Some(interval);
        self.running = true;
        Ok(())
    }

    async fn next_frame(&mut self) -> Result<VideoFrame, VideoError> {
        if !self.running {
            return Err(VideoError::NotStarted);
        }
        if let Some(pacer) = &mut self.pacer {
            pacer.tick().await;
        }

        self.frame_id = self.frame_id.saturating_add(1);
        let w = self.width as usize;
        let h = self.height as usize;
        let row_bytes = w * 3;
        let bar_w = 32.min(w);
        let bar_x = usize::try_from((self.frame_id * 8) % u64::from(self.width)).unwrap_or(0);

        let build_row = |bg: [u8; 3]| {
            let mut row = vec![0_u8; row_bytes];
            for px in row.as_chunks_mut::<3>().0 {
                *px = bg;
            }
            for dx in 0..bar_w {
                let x = (bar_x + dx) % w;
                let off = x * 3;
                row[off] = 245;
                row[off + 1] = 158;
                row[off + 2] = 11;
            }
            row
        };

        let sky_row = build_row([18, 36, 64]);
        let ground_row = build_row([24, 52, 38]);
        let mut rgb = vec![0_u8; row_bytes * h];
        let half = h / 2;
        for y in 0..half {
            let start = y * row_bytes;
            rgb[start..start + row_bytes].copy_from_slice(&sky_row);
        }
        for y in half..h {
            let start = y * row_bytes;
            rgb[start..start + row_bytes].copy_from_slice(&ground_row);
        }

        Ok(VideoFrame {
            frame_id: self.frame_id,
            timestamp_ms: now_epoch_ms(),
            width: self.width,
            height: self.height,
            format: PixelFormat::Rgb24,
            data: Bytes::from(rgb),
            is_keyframe: true,
        })
    }

    async fn stop(&mut self) -> Result<(), VideoError> {
        self.running = false;
        self.pacer = None;
        Ok(())
    }

    fn is_running(&self) -> bool {
        self.running
    }
}
