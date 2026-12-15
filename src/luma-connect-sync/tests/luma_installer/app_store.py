# SPDX-License-Identifier: Apache-2.0
"""The store's trees (luma_installer.app_store): none."""


class Store:
    def read_record(self, commit: str) -> dict:
        raise KeyError(commit)
