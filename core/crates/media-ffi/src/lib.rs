//! Thin safe Rust FFI wrapper over `libavcodec` + `libswscale` for on-demand HEVC (H.265) decoding.
//!
//! Attempts Intel VA-API (`/dev/dri/renderD128`) hardware decoding when requested and falls back
//! transparently to software CPU HEVC decoding on hosts without VA-API.

use std::ffi::c_int;
use std::ptr::NonNull;

use thiserror::Error;

#[repr(C)]
struct HevcDecoderHandle {
    _private: [u8; 0],
}

unsafe extern "C" {
    fn hevc_decoder_create(
        prefer_vaapi: c_int,
        out_using_vaapi: *mut c_int,
    ) -> *mut HevcDecoderHandle;
    fn hevc_decoder_destroy(h: *mut HevcDecoderHandle);
    fn hevc_decoder_decode_rgb24(
        h: *mut HevcDecoderHandle,
        data: *const u8,
        len: usize,
        out_rgb: *mut *const u8,
        out_width: *mut c_int,
        out_height: *mut c_int,
        out_len: *mut usize,
    ) -> c_int;
}

/// Decoded packed RGB24 video frame produced by [`HevcDecoder`].
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DecodedRgbFrame {
    pub width: u32,
    pub height: u32,
    pub rgb24: Vec<u8>,
}

/// Errors returned by [`HevcDecoder`].
#[derive(Debug, Error)]
pub enum DecodeError {
    #[error("failed to initialize libavcodec HEVC decoder")]
    InitFailed,
    #[error("invalid empty HEVC access unit")]
    EmptyInput,
    #[error("libavcodec/libswscale decode error (code {0})")]
    Codec(i32),
}

/// Safe, `Send` HEVC Annex-B decoder wrapping `libavcodec` + `libswscale`.
pub struct HevcDecoder {
    handle: NonNull<HevcDecoderHandle>,
    using_vaapi: bool,
}

// SAFETY: `HevcDecoderHandle` owns its `AVCodecContext` / `SwsContext` exclusively and is never
// aliased across threads; only `&mut self` mutates it (suitable for `tokio::task::spawn_blocking`).
unsafe impl Send for HevcDecoder {}

impl HevcDecoder {
    /// Creates a new HEVC decoder, optionally probing Intel VA-API with automatic CPU fallback.
    pub fn new(prefer_vaapi: bool) -> Result<Self, DecodeError> {
        let mut using_vaapi: c_int = 0;
        // SAFETY: `out_using_vaapi` is a valid stack pointer.
        let raw = unsafe { hevc_decoder_create(c_int::from(prefer_vaapi), &raw mut using_vaapi) };
        let handle = NonNull::new(raw).ok_or(DecodeError::InitFailed)?;
        Ok(Self {
            handle,
            using_vaapi: using_vaapi != 0,
        })
    }

    /// Returns `true` if Intel VA-API hardware acceleration is active.
    pub const fn is_vaapi(&self) -> bool {
        self.using_vaapi
    }

    /// Decodes a single Annex-B HEVC access unit into packed `RGB24`.
    ///
    /// Returns `Ok(None)` when the decoder needs additional packets (`EAGAIN`).
    pub fn decode_annexb(&mut self, data: &[u8]) -> Result<Option<DecodedRgbFrame>, DecodeError> {
        if data.is_empty() {
            return Err(DecodeError::EmptyInput);
        }

        let mut out_ptr: *const u8 = std::ptr::null();
        let mut out_w: c_int = 0;
        let mut out_h: c_int = 0;
        let mut out_len: usize = 0;

        // SAFETY: `self.handle` is valid, `data` is valid for `data.len()`, and output pointers are valid.
        let rc = unsafe {
            hevc_decoder_decode_rgb24(
                self.handle.as_ptr(),
                data.as_ptr(),
                data.len(),
                &raw mut out_ptr,
                &raw mut out_w,
                &raw mut out_h,
                &raw mut out_len,
            )
        };

        if rc == 0 {
            return Ok(None);
        }
        if rc < 0 {
            return Err(DecodeError::Codec(rc));
        }

        let width = u32::try_from(out_w).map_err(|_| DecodeError::Codec(-1))?;
        let height = u32::try_from(out_h).map_err(|_| DecodeError::Codec(-1))?;
        if out_ptr.is_null() || out_len != (width as usize) * (height as usize) * 3 {
            return Err(DecodeError::Codec(-2));
        }

        // SAFETY: C side guarantees `out_ptr` points to `out_len` initialized bytes until next call.
        let slice = unsafe { std::slice::from_raw_parts(out_ptr, out_len) };
        Ok(Some(DecodedRgbFrame {
            width,
            height,
            rgb24: slice.to_vec(),
        }))
    }
}

impl Drop for HevcDecoder {
    fn drop(&mut self) {
        // SAFETY: `self.handle` was allocated by `hevc_decoder_create` and is destroyed once.
        unsafe { hevc_decoder_destroy(self.handle.as_ptr()) };
    }
}

#[cfg(test)]
mod tests {
    use std::process::Command;

    use super::*;

    #[test]
    fn decodes_720p_hevc_annexb_idr_to_rgb24() {
        // Generate a tiny 2-frame 1280x720 HEVC Annex-B bitstream in memory via ffmpeg testsrc2.
        let output = Command::new("ffmpeg")
            .args([
                "-nostdin",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=1280x720:rate=30:duration=0.1",
                "-frames:v",
                "2",
                "-c:v",
                "libx265",
                "-preset",
                "ultrafast",
                "-x265-params",
                "log-level=error:keyint=1:repeat-headers=1",
                "-f",
                "hevc",
                "pipe:1",
            ])
            .output()
            .expect("ffmpeg libx265 test fixture");
        assert!(output.status.success(), "ffmpeg failed");
        assert!(!output.stdout.is_empty(), "empty HEVC bitstream");

        let mut decoder =
            HevcDecoder::new(true).expect("create HevcDecoder (VA-API or CPU fallback)");
        let frame = decoder
            .decode_annexb(&output.stdout)
            .expect("decode should succeed")
            .expect("expected decoded 720p frame");

        assert_eq!(frame.width, 1280);
        assert_eq!(frame.height, 720);
        assert_eq!(frame.rgb24.len(), 1280 * 720 * 3);
        assert!(
            frame.rgb24.iter().any(|&b| b > 20),
            "frame should be non-blank"
        );
    }
}
