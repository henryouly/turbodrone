//! Helpers for converting `retina` HVCC (`hvcC`) extradata and length-prefixed HEVC frames
//! into Annex-B (`00 00 00 01`) byte streams for `libavcodec` (`media-ffi`).

const START_CODE: [u8; 4] = [0x00, 0x00, 0x00, 0x01];

/// Extracts Annex-B parameter-set NALUs (VPS/SPS/PPS) from an ISO/IEC 14496-15 `hvcC` box.
///
/// If `extra_data` already begins with an Annex-B start code (`00 00 00 01` or `00 00 01`),
/// it is returned verbatim.
pub fn hvcc_extradata_to_annexb(extra_data: &[u8]) -> Vec<u8> {
    if extra_data.starts_with(&START_CODE) || extra_data.starts_with(&[0x00, 0x00, 0x01]) {
        return extra_data.to_vec();
    }
    // HEVCDecoderConfigurationRecord header is 23 bytes before `numOfArrays`.
    if extra_data.len() < 23 {
        return Vec::new();
    }

    let num_arrays = usize::from(extra_data[22]);
    let mut pos = 23;
    let mut out = Vec::with_capacity(extra_data.len() + 32);

    for _ in 0..num_arrays {
        if pos + 3 > extra_data.len() {
            break;
        }
        // Byte `extra_data[pos]` holds array_completeness + NAL unit type.
        let num_nalus = usize::from(u16::from_be_bytes([
            extra_data[pos + 1],
            extra_data[pos + 2],
        ]));
        pos += 3;

        for _ in 0..num_nalus {
            if pos + 2 > extra_data.len() {
                break;
            }
            let nalu_len = usize::from(u16::from_be_bytes([extra_data[pos], extra_data[pos + 1]]));
            pos += 2;
            if pos + nalu_len > extra_data.len() {
                break;
            }
            out.extend_from_slice(&START_CODE);
            out.extend_from_slice(&extra_data[pos..pos + nalu_len]);
            pos += nalu_len;
        }
    }

    out
}

/// Converts a 4-byte length-prefixed HEVC frame from `retina` into an Annex-B access unit,
/// prepending `annexb_param_sets` (VPS/SPS/PPS) when `prepend_params` is `true` (IDR frames).
pub fn length_prefixed_to_annexb(
    frame_data: &[u8],
    annexb_param_sets: &[u8],
    prepend_params: bool,
) -> Vec<u8> {
    let mut out = Vec::with_capacity(
        frame_data.len()
            + if prepend_params {
                annexb_param_sets.len()
            } else {
                0
            }
            + 16,
    );
    if prepend_params && !annexb_param_sets.is_empty() {
        out.extend_from_slice(annexb_param_sets);
    }

    // If data is already Annex-B, copy verbatim.
    if frame_data.starts_with(&START_CODE) || frame_data.starts_with(&[0x00, 0x00, 0x01]) {
        out.extend_from_slice(frame_data);
        return out;
    }

    let mut pos = 0;
    while pos + 4 <= frame_data.len() {
        let len = u32::from_be_bytes([
            frame_data[pos],
            frame_data[pos + 1],
            frame_data[pos + 2],
            frame_data[pos + 3],
        ]) as usize;
        pos += 4;
        if len == 0 || pos + len > frame_data.len() {
            break;
        }
        out.extend_from_slice(&START_CODE);
        out.extend_from_slice(&frame_data[pos..pos + len]);
        pos += len;
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn converts_4byte_length_prefixed_nalus_to_annexb() {
        let mut frame = Vec::new();
        frame.extend_from_slice(&3_u32.to_be_bytes());
        frame.extend_from_slice(&[0x26, 0x01, 0xAA]);
        frame.extend_from_slice(&2_u32.to_be_bytes());
        frame.extend_from_slice(&[0x02, 0xBB]);

        let params = [0x00, 0x00, 0x00, 0x01, 0x40, 0x01];
        let out = length_prefixed_to_annexb(&frame, &params, true);
        assert_eq!(
            out,
            vec![
                0x00, 0x00, 0x00, 0x01, 0x40, 0x01, // VPS
                0x00, 0x00, 0x00, 0x01, 0x26, 0x01, 0xAA, // IDR
                0x00, 0x00, 0x00, 0x01, 0x02, 0xBB, // Trail
            ]
        );
    }
}
