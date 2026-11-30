// SPDX-License-Identifier: Apache-2.0
// Hop latency probe: a headless FreeRDP client that decodes in software, clicks the host's hop-flip window
// and times the frame in which the sampled pixel changes (input to decoded frame), or counts content
// frames per second. Takes FreeRDP's own arguments; PROBE_MODE=latency|fps, PROBE_N (clicks), PROBE_SECS.
// Prints one JSON line. Build: cc -O2 hop-probe.c $(pkg-config --cflags --libs freerdp3 freerdp-client3 winpr3)
#include <freerdp/freerdp.h>
#include <freerdp/client.h>
#include <freerdp/client/cmdline.h>
#include <freerdp/gdi/gdi.h>
#include <freerdp/event.h>
#include <freerdp/input.h>
#include <winpr/synch.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

typedef struct { rdpClientContext common; } ProbeContext;

static double now_ms(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec * 1e3 + t.tv_nsec / 1e6; }

static pBeginPaint orig_begin; static pEndPaint orig_end;
static long frames; static int last_px = -1; static long px_changes; static double last_change;

static int sample(rdpGdi* gdi) {
	if (!gdi || !gdi->primary_buffer) return -1;
	UINT32 x = gdi->width / 2, y = gdi->height / 2;
	const BYTE* p = gdi->primary_buffer + (size_t)y * gdi->stride + (size_t)x * 4;
	return (p[0] + p[1] + p[2]) / 3;
}

static BOOL probe_end_paint(rdpContext* ctx) {
	frames++;
	int px = sample(ctx->gdi);
	if (px >= 0 && last_px >= 0 && abs(px - last_px) > 60) { px_changes++; last_change = now_ms(); }
	if (px >= 0) last_px = px;
	return orig_end ? orig_end(ctx) : TRUE;
}

static BOOL probe_pre_connect(freerdp* instance) {
	PubSub_SubscribeChannelConnected(instance->context->pubSub, freerdp_client_OnChannelConnectedEventHandler);
	PubSub_SubscribeChannelDisconnected(instance->context->pubSub, freerdp_client_OnChannelDisconnectedEventHandler);
	return TRUE;
}

static BOOL probe_post_connect(freerdp* instance) {
	if (!gdi_init(instance, PIXEL_FORMAT_BGRX32)) return FALSE;
	rdpUpdate* u = instance->context->update;
	orig_begin = u->BeginPaint; orig_end = u->EndPaint;
	u->EndPaint = probe_end_paint;
	return TRUE;
}

static void probe_post_disconnect(freerdp* instance) { gdi_free(instance); }

static BOOL probe_client_new(freerdp* instance, rdpContext* context) {
	(void)context;
	instance->PreConnect = probe_pre_connect;
	instance->PostConnect = probe_post_connect;
	instance->PostDisconnect = probe_post_disconnect;
	instance->AuthenticateEx = client_cli_authenticate_ex;
	instance->VerifyCertificateEx = client_cli_verify_certificate_ex;
	instance->VerifyChangedCertificateEx = client_cli_verify_changed_certificate_ex;
	instance->LoadChannels = freerdp_client_load_channels;
	return TRUE;
}

static void pump(rdpContext* ctx, double until) {
	HANDLE h[MAXIMUM_WAIT_OBJECTS];
	while (now_ms() < until && !freerdp_shall_disconnect_context(ctx)) {
		DWORD n = freerdp_get_event_handles(ctx, h, ARRAYSIZE(h));
		if (n == 0) return;
		WaitForMultipleObjects(n, h, FALSE, 1);
		if (!freerdp_check_event_handles(ctx)) return;
	}
}

static int cmp(const void* a, const void* b) { double d = *(const double*)a - *(const double*)b; return d < 0 ? -1 : d > 0; }

int main(int argc, char** argv) {
	RDP_CLIENT_ENTRY_POINTS ep = { 0 };
	ep.Version = RDP_CLIENT_INTERFACE_VERSION; ep.Size = sizeof(ep); ep.ContextSize = sizeof(ProbeContext);
	ep.ClientNew = probe_client_new;
	rdpContext* ctx = freerdp_client_context_new(&ep);
	if (!ctx) return 2;
	int st = freerdp_client_settings_parse_command_line(ctx->settings, argc, argv, FALSE);
	if (st != 0) { freerdp_client_settings_command_line_status_print(ctx->settings, st, argc, argv); return 2; }
	if (!freerdp_connect(ctx->instance)) { fprintf(stderr, "connect failed\n"); return 3; }
	const char* mode = getenv("PROBE_MODE") ? getenv("PROBE_MODE") : "latency";
	int n = getenv("PROBE_N") ? atoi(getenv("PROBE_N")) : 30;
	double secs = getenv("PROBE_SECS") ? atof(getenv("PROBE_SECS")) : 10;
	rdpInput* in = ctx->input;
	pump(ctx, now_ms() + 3000);
	UINT16 cx = ctx->gdi ? ctx->gdi->width / 2 : 100, cy = ctx->gdi ? ctx->gdi->height / 2 : 100;
	for (int i = 0; i < 3; i++) { freerdp_input_send_mouse_event(in, PTR_FLAGS_MOVE, cx + i, cy); pump(ctx, now_ms() + 100); }
	pump(ctx, now_ms() + 1000);
	UINT32 codec = freerdp_settings_get_bool(ctx->settings, FreeRDP_GfxAVC444) ? 444 : freerdp_settings_get_bool(ctx->settings, FreeRDP_GfxH264) ? 420 : 0;
	if (strcmp(mode, "fps") == 0) {
		long f0 = frames, c0 = px_changes; double t0 = now_ms();
		pump(ctx, t0 + secs * 1000);
		double dt = (now_ms() - t0) / 1000;
		printf("{\"mode\":\"fps\",\"seconds\":%.1f,\"paints_per_s\":%.1f,\"content_fps\":%.1f,\"size\":\"%ux%u\",\"avc_setting\":%u}\n",
		       dt, (frames - f0) / dt, (px_changes - c0) / dt, ctx->gdi->width, ctx->gdi->height, codec);
	} else {
		double* lat = calloc(n, sizeof(double)); int got = 0, miss = 0;
		for (int i = 0; i < n; i++) {
			long c0 = px_changes; double t0 = now_ms();
			freerdp_input_send_mouse_event(in, PTR_FLAGS_BUTTON1 | PTR_FLAGS_DOWN, cx, cy);
			freerdp_input_send_mouse_event(in, PTR_FLAGS_BUTTON1, cx, cy);
			while (px_changes == c0 && now_ms() - t0 < 2000 && !freerdp_shall_disconnect_context(ctx)) pump(ctx, now_ms() + 1);
			if (px_changes != c0) lat[got++] = last_change - t0; else miss++;
			pump(ctx, now_ms() + 150 + rand() % 200);
		}
		qsort(lat, got, sizeof(double), cmp);
		double sum = 0; for (int i = 0; i < got; i++) sum += lat[i];
		printf("{\"mode\":\"latency\",\"n\":%d,\"missed\":%d,\"mean_ms\":%.1f,\"p50_ms\":%.1f,\"p95_ms\":%.1f,\"min_ms\":%.1f,\"max_ms\":%.1f,\"size\":\"%ux%u\",\"avc_setting\":%u}\n",
		       got, miss, got ? sum / got : 0, got ? lat[got / 2] : 0, got ? lat[(int)(got * 0.95) < got ? (int)(got * 0.95) : got - 1] : 0,
		       got ? lat[0] : 0, got ? lat[got - 1] : 0, ctx->gdi->width, ctx->gdi->height, codec);
	}
	freerdp_disconnect(ctx->instance);
	freerdp_client_context_free(ctx);
	return 0;
}
