# SPDX-License-Identifier: Apache-2.0
"""Service configuration: one JSON file, every path explicit."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT = "/etc/luma/depot-review.json"


@dataclass
class Config:
    hub: str = "https://hub.simplyluma.com"
    token_file: str = "/srv/luma-build/depot-keys/secrets/hub-pipeline.token"
    paths: dict = field(default_factory=lambda: {
        "claim_check": "/api/depot/pipeline/checks/claim",
        "report_check": "/api/depot/pipeline/checks/{id}/report",
        "check_screenshot": "/api/depot/pipeline/checks/{id}/screenshot",
        "claim_publish": "/api/depot/pipeline/publish/claim",
        "report_publish": "/api/depot/pipeline/publish/{id}/report",
        "claim_withdraw": "/api/depot/pipeline/withdraw/claim",
        "report_withdraw": "/api/depot/pipeline/withdraw/{id}/report",
        "catalogue": "/api/depot/catalogue",
    })
    # The deployed checkout of SimplyLuma/luma the service runs from.
    source: Path = Path("/srv/luma-build/depot-review/source")
    work: Path = Path("/srv/dev-storage/depot-review/work")
    state: Path = Path("/srv/dev-storage/depot-review/state")
    publish_root: Path = Path("/srv/luma-build/depot-review")
    storage_conf: Path = Path("/srv/dev-storage/depot-review/storage.conf")
    review_image: str = "localhost/luma-depot-review:1"
    signer_image: str = ""
    clamav_db: Path = Path("/srv/dev-storage/depot-review/clamav")
    vm_base: Path = Path("/srv/dev-storage/depot-review/vm/base-x86_64.qcow2")
    vm_key: Path = Path("/srv/dev-storage/depot-review/vm/review-key")
    depot_root: Path = Path("/srv/luma-build/n1105-depot/depot-root")
    depot_keys: Path = Path("/srv/luma-build/depot-keys")
    branch: str = "stable"
    # False signs into depot_root but never uploads it (rehearsals on a staging copy).
    sync_remote: bool = True
    publication_locks: list = field(default_factory=lambda: ["/srv/luma-build/depot-publication.lock"])
    catalogue_key: Path = Path("/srv/luma-build/depot-keys/minisign/depot-catalogue-v1.key")
    catalogue_pub: Path = Path("/srv/luma-build/depot-keys/minisign/depot-catalogue-v1.pub")
    catalogue_dest: str = "depot/catalogue/v1/"
    catalogue_url: str = "https://dl.simplyluma.com/depot/catalogue/v1/catalogue.json"
    media_base: str = "https://media.simplyluma.com/depot/"
    media_prefix: str = "depot/"
    r2_account: str = "30f2bc572e1ef22b91d30d096f6ffdfa"
    r2_bucket: str = "luma-images"
    r2_credentials: Path = Path("/root/.config/luma-maintainer-publisher")
    poll_seconds: int = 20
    catalogue_seconds: int = 60
    # False skips catalogue publishing (rehearsals against a stand-in Hub).
    publish_catalogue: bool = True
    # The installed Depot's catalog-4/catalog-3, signed by scripts/depot/sign-catalog.py.
    publish_catalog4: bool = True
    max_upload_bytes: int = 4 * 1024 ** 3
    vm_arches: list = field(default_factory=lambda: ["x86_64"])
    # The review VM's lane on the shared build server (the luma-heavy conform-lane
    # pattern: one review VM beside one build). It boots only with vm_memory_mib
    # plus vm_reserve_mib available and luma-heavy.slice not frozen.
    vm_lock: str = "/var/lock/luma-heavy-review.lock"
    vm_memory_mib: int = 6144
    vm_cpus: int = 4
    vm_reserve_mib: int = 4096
    vm_slot_wait_seconds: int = 2700
    # Seconds between attempts when Depot's own checks couldn't run (VM boot,
    # screen, host capacity); after the last one the report is couldnt_run.
    infra_retry_delays: list = field(default_factory=lambda: [300, 900, 2700])
    # A known-good app on the Luma runtime (Depot Hello, testapp/build.sh). When a
    # submitted app doesn't launch, it runs on the same VM; if it fails too, the
    # VM is at fault and the result is couldnt_run, not a finding.
    control_bundle: Path = Path("/srv/dev-storage/depot-review/testapp/depot-hello-1.1-x86_64.flatpak")
    control_app_id: str = "io.github.nmcmil.DepotHello"
    # Per CPU, the Luma base a Mod's layer is checked against: a listing written by
    # `python3 -m luma_mods.layer_guard listing --ostree-repo REPO --ref luma/1/<arch>/stable`.
    # Without one, Mod checks end in attention, never in a pass.
    mod_base_listings: dict = field(default_factory=dict)

    @classmethod
    def load(cls, path: str | None = None) -> "Config":
        config = cls()
        file = Path(path or DEFAULT)
        if file.exists():
            for key, value in json.loads(file.read_text()).items():
                if not hasattr(config, key):
                    raise ValueError(f"unknown setting {key}")
                current = getattr(config, key)
                if isinstance(current, Path):
                    value = Path(value)
                elif isinstance(current, dict):
                    value = {**current, **value}
                setattr(config, key, value)
        return config
