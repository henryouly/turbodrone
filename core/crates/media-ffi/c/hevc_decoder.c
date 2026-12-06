#include "hevc_decoder.h"

#include <stdlib.h>
#include <string.h>

#include <libavcodec/avcodec.h>
#include <libavutil/hwcontext.h>
#include <libavutil/imgutils.h>
#include <libavutil/log.h>
#include <libavutil/pixfmt.h>
#include <libswscale/swscale.h>

struct HevcDecoderHandle {
    AVCodecContext *ctx;
    AVBufferRef *hw_device_ctx;
    AVPacket *pkt;
    AVFrame *frame;
    AVFrame *sw_frame;
    struct SwsContext *sws;
    uint8_t *rgb_buf;
    size_t rgb_cap;
    int using_vaapi;
};

static enum AVPixelFormat get_vaapi_format(AVCodecContext *ctx, const enum AVPixelFormat *pix_fmts) {
    (void)ctx;
    for (const enum AVPixelFormat *p = pix_fmts; *p != AV_PIX_FMT_NONE; p++) {
        if (*p == AV_PIX_FMT_VAAPI) {
            return *p;
        }
    }
    return pix_fmts[0];
}

HevcDecoderHandle *video_decoder_create(int codec_id, int prefer_vaapi, int *out_using_vaapi) {
    av_log_set_level(AV_LOG_ERROR);

    enum AVCodecID av_codec_id =
        (codec_id == MEDIA_FFI_CODEC_H264) ? AV_CODEC_ID_H264 : AV_CODEC_ID_HEVC;
    const AVCodec *codec = avcodec_find_decoder(av_codec_id);
    if (!codec) {
        return NULL;
    }

    HevcDecoderHandle *h = (HevcDecoderHandle *)calloc(1, sizeof(HevcDecoderHandle));
    if (!h) {
        return NULL;
    }

    h->ctx = avcodec_alloc_context3(codec);
    h->pkt = av_packet_alloc();
    h->frame = av_frame_alloc();
    h->sw_frame = av_frame_alloc();
    if (!h->ctx || !h->pkt || !h->frame || !h->sw_frame) {
        hevc_decoder_destroy(h);
        return NULL;
    }

    h->ctx->flags |= AV_CODEC_FLAG_LOW_DELAY;
    h->ctx->thread_count = 2;

    if (prefer_vaapi) {
        if (av_hwdevice_ctx_create(&h->hw_device_ctx, AV_HWDEVICE_TYPE_VAAPI, "/dev/dri/renderD128", NULL, 0) == 0) {
            h->ctx->hw_device_ctx = av_buffer_ref(h->hw_device_ctx);
            h->ctx->get_format = get_vaapi_format;
            h->using_vaapi = 1;
        }
    }

    if (avcodec_open2(h->ctx, codec, NULL) < 0) {
        // If VA-API open failed, cleanly fall back to software CPU decode.
        if (h->using_vaapi) {
            avcodec_free_context(&h->ctx);
            av_buffer_unref(&h->hw_device_ctx);
            h->using_vaapi = 0;
            h->ctx = avcodec_alloc_context3(codec);
            if (!h->ctx) {
                hevc_decoder_destroy(h);
                return NULL;
            }
            h->ctx->flags |= AV_CODEC_FLAG_LOW_DELAY;
            h->ctx->thread_count = 2;
            if (avcodec_open2(h->ctx, codec, NULL) < 0) {
                hevc_decoder_destroy(h);
                return NULL;
            }
        } else {
            hevc_decoder_destroy(h);
            return NULL;
        }
    }

    if (out_using_vaapi) {
        *out_using_vaapi = h->using_vaapi;
    }
    return h;
}

HevcDecoderHandle *hevc_decoder_create(int prefer_vaapi, int *out_using_vaapi) {
    return video_decoder_create(MEDIA_FFI_CODEC_HEVC, prefer_vaapi, out_using_vaapi);
}

void hevc_decoder_destroy(HevcDecoderHandle *h) {
    if (!h) {
        return;
    }
    if (h->sws) {
        sws_freeContext(h->sws);
    }
    if (h->rgb_buf) {
        av_free(h->rgb_buf);
    }
    if (h->sw_frame) {
        av_frame_free(&h->sw_frame);
    }
    if (h->frame) {
        av_frame_free(&h->frame);
    }
    if (h->pkt) {
        av_packet_free(&h->pkt);
    }
    if (h->ctx) {
        avcodec_free_context(&h->ctx);
    }
    if (h->hw_device_ctx) {
        av_buffer_unref(&h->hw_device_ctx);
    }
    free(h);
}

int hevc_decoder_decode_rgb24(
    HevcDecoderHandle *h,
    const uint8_t *data,
    size_t len,
    const uint8_t **out_rgb,
    int *out_width,
    int *out_height,
    size_t *out_len
) {
    if (!h || !data || len == 0 || !out_rgb || !out_width || !out_height || !out_len) {
        return AVERROR(EINVAL);
    }

    av_packet_unref(h->pkt);
    if (av_new_packet(h->pkt, (int)len) < 0) {
        return AVERROR(ENOMEM);
    }
    memcpy(h->pkt->data, data, len);

    int ret = avcodec_send_packet(h->ctx, h->pkt);
    av_packet_unref(h->pkt);
    if (ret < 0 && ret != AVERROR(EAGAIN)) {
        return ret;
    }

    av_frame_unref(h->frame);
    ret = avcodec_receive_frame(h->ctx, h->frame);
    if (ret == AVERROR(EAGAIN) || ret == AVERROR_EOF) {
        return 0;
    }
    if (ret < 0) {
        return ret;
    }

    AVFrame *src = h->frame;
    if (h->frame->format == AV_PIX_FMT_VAAPI) {
        av_frame_unref(h->sw_frame);
        ret = av_hwframe_transfer_data(h->sw_frame, h->frame, 0);
        if (ret < 0) {
            return ret;
        }
        src = h->sw_frame;
    }

    int w = src->width;
    int h_px = src->height;
    if (w <= 0 || h_px <= 0) {
        return AVERROR_INVALIDDATA;
    }

    size_t needed = (size_t)w * (size_t)h_px * 3;
    if (needed > h->rgb_cap) {
        uint8_t *new_buf = (uint8_t *)av_malloc(needed);
        if (!new_buf) {
            return AVERROR(ENOMEM);
        }
        av_free(h->rgb_buf);
        h->rgb_buf = new_buf;
        h->rgb_cap = needed;
    }

    h->sws = sws_getCachedContext(
        h->sws,
        w,
        h_px,
        (enum AVPixelFormat)src->format,
        w,
        h_px,
        AV_PIX_FMT_RGB24,
        SWS_BILINEAR,
        NULL,
        NULL,
        NULL
    );
    if (!h->sws) {
        return AVERROR(ENOMEM);
    }

    uint8_t *dst_data[4] = { h->rgb_buf, NULL, NULL, NULL };
    int dst_linesize[4] = { w * 3, 0, 0, 0 };
    sws_scale(h->sws, (const uint8_t *const *)src->data, src->linesize, 0, h_px, dst_data, dst_linesize);

    *out_rgb = h->rgb_buf;
    *out_width = w;
    *out_height = h_px;
    *out_len = needed;
    return 1;
}
