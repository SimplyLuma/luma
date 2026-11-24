/* SPDX-License-Identifier: Apache-2.0 */
/* Bionic ships the kernel's scsi_proto.h; glibc's <scsi/scsi.h> carries what rpmb.c uses. */
#pragma once
#include <scsi/scsi.h>
#ifndef SECURITY_PROTOCOL_IN
#define SECURITY_PROTOCOL_IN 0xa2
#endif
#ifndef SECURITY_PROTOCOL_OUT
#define SECURITY_PROTOCOL_OUT 0xb5
#endif
