# SPDX-License-Identifier: Apache-2.0
"""Valet's records of store apps (luma_installer.desktop): none installed."""


def iter_records():
    return iter(())


def read_record(app_id: str) -> dict:
    raise FileNotFoundError(app_id)
