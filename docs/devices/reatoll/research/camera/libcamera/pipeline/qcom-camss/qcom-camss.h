/* SPDX-License-Identifier: LGPL-2.1-or-later */
/*
 * Copyright (C) 2026, Luma Phone Project
 *
 * Pipeline handler for Qualcomm CAMSS (Camera SubSystem)
 *
 * SKELETON / DESIGN REFERENCE — not a complete implementation.
 * See README.md in this directory for the full design discussion.
 *
 * For a working solution today, use the patched 'simple' pipeline handler
 * (see ../../patches/0001-simple-pipeline-add-qcom-camss.patch).
 */

#pragma once

#include <map>
#include <memory>
#include <vector>

#include <libcamera/camera.h>
#include <libcamera/geometry.h>
#include <libcamera/stream.h>

#include "libcamera/internal/camera_sensor.h"
#include "libcamera/internal/delayed_controls.h"
#include "libcamera/internal/media_device.h"
#include "libcamera/internal/pipeline_handler.h"
#include "libcamera/internal/v4l2_subdevice.h"
#include "libcamera/internal/v4l2_videodevice.h"

namespace libcamera {

class Camera;
class CameraManager;
class MediaDevice;
class MediaEntity;
class Request;
class V4L2Device;
class V4L2Subdevice;
class V4L2VideoDevice;

LOG_DECLARE_CATEGORY(QcomCamssPipeline)

/*
 * CAMSS hardware topology on SM7125 (Realme 6 Pro / reatoll):
 *
 *   4× CSIPHY  (msm_csiphy0-3)   — CSI-2/C-PHY receivers
 *   3× CSID    (msm_csid0-2)      — CSI-2 decoders (RDI path)
 *   3× VFE     (msm_vfe0-2)       — ISPs, each with:
 *                                     ├── rdi0-3  (raw dump interfaces)
 *                                     └── pix     (processed output)
 *   12× video  (msm_vfe{0,1,2}_video{0-3})
 *
 * Sensor connections (from device tree):
 *   s5kgw1  (64MP main)    → CSIPHY0 → CSID0 → VFE0
 *   hi846   (8MP ultrawide) → CSIPHY1 → CSID1 → VFE1
 *   imx471  (16MP front)   → CSIPHY2 → CSID2 → VFE2
 *   s5k3m5  (13MP tele)    → CSIPHY3 → CSID0 → VFE0
 *   gc2375h (2MP depth)    → CSIPHY3 → CSID1 → VFE1
 *   gc8054  (8MP front UW) → CSIPHY1 → CSID2 → VFE2
 */

class QcomCamssPipelineHandler;

struct QcomCamssCameraData : public Camera::Private
{
	QcomCamssCameraData(QcomCamssPipelineHandler *pipe,
			    unsigned int numStreams,
			    MediaEntity *sensor);

	bool isValid() const { return sensor_ != nullptr; }
	QcomCamssPipelineHandler *pipe();

	int init();
	int start();
	void stop();

	int queueRequest(Request *request);
	bool matchStream(const StreamConfiguration &config) const;

	/* Pipeline entities for this camera */
	MediaEntity *sensor_;
	V4L2Subdevice *csiphy_;
	V4L2Subdevice *csid_;
	V4L2Subdevice *vfe_;
	V4L2VideoDevice *video_;

	/* Sensor helper for gain/exposure control */
	std::unique_ptr<CameraSensor> cameraSensor_;

	/* Delayed controls for exposure/gain */
	DelayedControls delayedControls_;

private:
	QcomCamssPipelineHandler *pipe_;
	unsigned int numStreams_;
};

class QcomCamssPipelineHandler : public PipelineHandler
{
public:
	QcomCamssPipelineHandler(CameraManager *cm);
	~QcomCamssPipelineHandler();

	bool match(DeviceEnumerator *enumerator) override;

	CameraConfiguration generateConfiguration(Camera *camera,
						  const StreamRoles &roles) override;
	int configure(Camera *camera, CameraConfiguration *config) override;

	int exportFrameBuffers(Camera *camera, Stream *stream,
			       std::vector<FrameBuffer> &buffers) override;

	int start(Camera *camera) override;
	void stop(Camera *camera) override;

	int queueRequest(Request *request) override;

	bool acquirePipeline(Camera *camera);
	void releasePipeline(Camera *camera);

	V4L2Subdevice *subdev(MediaEntity *entity);
	V4L2VideoDevice *video(MediaEntity *entity);

private:
	std::unique_ptr<QcomCamssCameraData> createCameraData(MediaEntity *sensor,
							      unsigned int numStreams);
	int enumerateConfigurations(Camera *camera);

	MediaDevice *media_;

	/* All V4L2 devices used by any camera, keyed by entity */
	std::map<MediaEntity *, V4L2Subdevice> subdevs_;
	std::map<MediaEntity *, V4L2VideoDevice> videos_;

	/* Camera data instances */
	std::vector<std::unique_ptr<QcomCamssCameraData>> cameras_;

	/* Pipeline reservation for exclusive access */
	std::map<MediaPad *, Camera *> reservations_;
};

} /* namespace libcamera */
