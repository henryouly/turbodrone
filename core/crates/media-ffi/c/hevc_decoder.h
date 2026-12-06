#ifndef MEDIA_FFI_HEVC_DECODER_H
#define MEDIA_FFI_HEVC_DECODER_H

#include <stddef.h>
#include <stdint.h>

typedef struct HevcDecoderHandle HevcDecoderHandle;

/* Codec IDs accepted by video_decoder_create. */
#define MEDIA_FFI_CODEC_HEVC 0
#define MEDIA_FFI_CODEC_H264 1

HevcDecoderHandle *video_decoder_create(int codec_id, int prefer_vaapi, int *out_using_vaapi);
HevcDecoderHandle *hevc_decoder_create(int prefer_vaapi, int *out_using_vaapi);
void hevc_decoder_destroy(HevcDecoderHandle *h);

/*
 * Decodes one Annex-B HEVC access unit into RGB24.
 * Returns:
 *   1 = decoded a frame (out_rgb points to internal buffer valid until next call/destroy)
 *   0 = decoder needs more input (EAGAIN)
 *  <0 = libavcodec/libswscale error code
 */
int hevc_decoder_decode_rgb24(
    HevcDecoderHandle *h,
    const uint8_t *data,
    size_t len,
    const uint8_t **out_rgb,
    int *out_width,
    int *out_height,
    size_t *out_len
);

#endif
