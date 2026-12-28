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
 *
 * A full implementation would need:
 *   1. VFE 680 ISP register programming (demosaic, gamma, CCM, NR blocks)
 *   2. Hardware 3A statistics parsing from VFE stats output
 *   3. CAMSS-specific buffer management (CMA/ion/DMA-buf)
 *   4. C-PHY configuration for s5kgw1 (3-phase CSIPHY)
 *   5. RDI vs PIX output path selection per stream
 */

#include "qcom-camss.h"

#include <algorithm>
#include <iostream>

#include <libcamera/base/log.h>

#include <libcamera/camera.h>
#include <libcamera/formats.h>
#include <libcamera/property_ids.h>

#include "libcamera/internal/camera_manager.h"
#include "libcamera/internal/camera_sensor.h"
#include "libcamera/internal/camera_sensor_properties.h"
#include "libcamera/internal/device_enumerator.h"
#include "libcamera/internal/media_device.h"
#include "libcamera/internal/request.h"
#include "libcamera/internal/v4l2_subdevice.h"
#include "libcamera/internal/v4l2_videodevice.h"

namespace libcamera {

LOG_DEFINE_CATEGORY(QcomCamssPipeline)

/* ---------------------------------------------------------------------------
 * QcomCamssCameraData
 * ------------------------------------------------------------------------- */

QcomCamssCameraData::QcomCamssCameraData(QcomCamssPipelineHandler *pipe,
					 unsigned int numStreams,
					 MediaEntity *sensor)
	: Camera::Private(pipe), pipe_(pipe), numStreams_(numStreams),
	  sensor_(sensor)
{
}

QcomCamssPipelineHandler *QcomCamssCameraData::pipe()
{
	return pipe_;
}

int QcomCamssCameraData::init()
{
	/*
	 * TODO: Implement camera initialization:
	 *   1. Find CSIPHY entity connected to sensor
	 *   2. Find CSID entity connected to CSIPHY
	 *   3. Find VFE entity connected to CSID
	 *   4. Find video node connected to VFE (RDI or PIX path)
	 *   5. Create CameraSensor helper for the sensor entity
	 *   6. Enumerate supported formats and sizes
	 *   7. Load IPA tuning file for this sensor
	 */
	return -ENODEV; /* Skeleton — not implemented */
}

int QcomCamssCameraData::start()
{
	/* TODO: Power on pipeline, start streaming */
	return -ENODEV;
}

void QcomCamssCameraData::stop()
{
	/* TODO: Stop streaming, power off pipeline */
}

int QcomCamssCameraData::queueRequest(Request *request)
{
	/* TODO: Queue buffers to video node, apply controls */
	return -ENODEV;
}

bool QcomCamssCameraData::matchStream(const StreamConfiguration &config) const
{
	/* TODO: Check if this camera can provide the requested stream config */
	return false;
}

/* ---------------------------------------------------------------------------
 * QcomCamssPipelineHandler
 * ------------------------------------------------------------------------- */

QcomCamssPipelineHandler::QcomCamssPipelineHandler(CameraManager *cm)
	: PipelineHandler(cm), media_(nullptr)
{
}

QcomCamssPipelineHandler::~QcomCamssPipelineHandler()
{
	/*
	 * TODO: Release all acquired resources, close V4L2 devices.
	 */
}

/*
 * match() — called by CameraManager during enumeration.
 *
 * For qcom-camss, we look for a media device whose driver is "qcom-camss"
 * and then enumerate all sensor entities to create camera instances.
 */
bool QcomCamssPipelineHandler::match(DeviceEnumerator *enumerator)
{
	/*
	 * TODO: Implement device matching:
	 *   1. Find media device with driver name "qcom-camss"
	 *   2. For each sensor entity in the media graph:
	 *        a. Create QcomCamssCameraData
	 *        b. Call init() to discover pipeline topology
	 *        c. If valid, register as a Camera
	 *   3. Return true if at least one camera was created
	 *
	 * Reference: see simple.cpp's match() for the BFS traversal pattern.
	 */

	MediaDevice *media = enumerator->mediaDeviceByDriver("qcom-camss");
	if (!media) {
		LOG(QcomCamssPipeline, Debug) << "No qcom-camss media device found";
		return false;
	}

	media_ = media;
	LOG(QcomCamssPipeline, Info) << "Found qcom-camss media device: "
				     << media->driver();

	/* Skeleton: enumerate sensors and create cameras */
	for (MediaEntity *entity : media->entities()) {
		if (entity->function() != MEDIA_ENT_F_CAM_SENSOR)
			continue;

		LOG(QcomCamssPipeline, Debug)
			<< "Found sensor entity: " << entity->name();

		auto data = createCameraData(entity, 1);
		if (data && data->init() == 0) {
			cameras_.push_back(std::move(data));
			/* Register camera with CameraManager */
			/* cameras_.back()->camera_->... */
		}
	}

	return !cameras_.empty();
}

std::unique_ptr<QcomCamssCameraData>
QcomCamssPipelineHandler::createCameraData(MediaEntity *sensor,
					   unsigned int numStreams)
{
	return std::make_unique<QcomCamssCameraData>(this, numStreams, sensor);
}

CameraConfiguration
QcomCamssPipelineHandler::generateConfiguration(Camera *camera,
						const StreamRoles &roles)
{
	/*
	 * TODO: Generate stream configurations for the requested roles.
	 *   - Viewfinder: small size, high framerate (e.g., 1920x1080@30)
	 *   - Still capture: full sensor resolution
	 *   - Video: 1080p/4K depending on sensor capability
	 *
	 * For raw capture via RDI, the pixel format will be a Bayer format
	 * (e.g., SRGGB10, SGRBG10). A software ISP or hardware PIX path
	 * converts to YUV/RGB.
	 */
	CameraConfiguration config;
	return config;
}

int QcomCamssPipelineHandler::configure(Camera *camera,
					CameraConfiguration *config)
{
	/*
	 * TODO: Apply the configuration to all pipeline entities:
	 *   1. Set sensor format (resolution, media bus format)
	 *   2. Propagate format through CSIPHY → CSID → VFE
	 *   3. Configure video node with matching pixel format
	 *   4. Set up VFE RDI or PIX path registers
	 */
	return -ENODEV;
}

int QcomCamssPipelineHandler::exportFrameBuffers(Camera *camera, Stream *stream,
						 std::vector<FrameBuffer> &buffers)
{
	/* TODO: Export DMA-buf fds for the stream's buffers */
	return -ENODEV;
}

int QcomCamssPipelineHandler::start(Camera *camera)
{
	/* TODO: Acquire pipeline, power on, start streaming */
	return -ENODEV;
}

void QcomCamssPipelineHandler::stop(Camera *camera)
{
	/* TODO: Stop streaming, power off, release pipeline */
}

int QcomCamssPipelineHandler::queueRequest(Request *request)
{
	/*
	 * TODO: For each buffer in the request:
	 *   1. Queue to the appropriate video node
	 *   2. Apply delayed controls (exposure, gain, AF position)
	 *   3. Handle buffer done callbacks
	 */
	return -ENODEV;
}

bool QcomCamssPipelineHandler::acquirePipeline(Camera *camera)
{
	/* TODO: Reserve media pads for exclusive access */
	return true;
}

void QcomCamssPipelineHandler::releasePipeline(Camera *camera)
{
	/* TODO: Release reserved media pads */
}

V4L2Subdevice *QcomCamssPipelineHandler::subdev(MediaEntity *entity)
{
	auto it = subdevs_.find(entity);
	if (it == subdevs_.end())
		return nullptr;
	return &it->second;
}

V4L2VideoDevice *QcomCamssPipelineHandler::video(MediaEntity *entity)
{
	auto it = videos_.find(entity);
	if (it == videos_.end())
		return nullptr;
	return &it->second;
}

int QcomCamssPipelineHandler::enumerateConfigurations(Camera *camera)
{
	/* TODO: Enumerate all valid stream configurations for this camera */
	return 0;
}

/* ---------------------------------------------------------------------------
 * Pipeline handler registration
 * ------------------------------------------------------------------------- */

PipelineHandler *PipelineHandler::create(CameraManager *cm)
{
	return new QcomCamssPipelineHandler(cm);
}

} /* namespace libcamera */
