# SPDX-License-Identifier: LGPL-2.1-or-later
#
# Build integration for the qcom-camss pipeline handler.
#
# To use this, add 'qcom-camss' to the pipelines option in the top-level
# meson.build and place this directory at:
#   src/libcamera/pipeline/qcom-camss/
#
# In the top-level src/libcamera/meson.build, add:
#   subdir('pipeline/qcom-camss')
#
# In src/libcamera/pipeline/meson.build, the pipeline handler needs to be
# registered in the pipelines array.

qcom_camss_sources = files([
    'qcom-camss.cpp',
])

qcom_camss_headers = files([
    'qcom-camss.h',
])

libcamera_sources += qcom_camss_sources
libcamera_headers += qcom_camss_headers

# The pipeline handler is compiled into the main libcamera shared library.
# No separate module is needed (unlike IPA modules which are dlopen'd).
