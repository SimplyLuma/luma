# SPDX-License-Identifier: Apache-2.0
"""Stands in for luma-application-installer, which every device has: with it the apps list can read store apps
(apps.listable_kinds), as on a device. Without it a test runs a device that can't, and an apps return that never
ends hid a fault once. This one has no store apps installed; a test that needs more patches these modules."""
