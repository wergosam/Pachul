from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(slots=True)
class SnapshotInfo:
    id: str
    name: str
    path: str
    created_at: str
    reason: str = ""
    read_only: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ExternalSnapshotInfo:
    provider: str
    name: str
    date: str
    tags: str = ""
    comments: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class DistroInfo:
    distro_id: str = "unknown"
    pretty_name: str = "Linux"
    family: str = "unknown"
    package_manager: str = "unknown"
    install_pipx_cmd: str = "pipx"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class SetupCheckItem:
    key: str
    label: str
    ok: bool
    detail: str
    action_label: str = ""
    action_command: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class SetupPlan:
    ready: bool
    distro: DistroInfo
    filesystem: str
    checks: list[SetupCheckItem] = field(default_factory=list)
    recommended_steps: list[str] = field(default_factory=list)
    summary: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["distro"] = self.distro.to_dict()
        data["checks"] = [c.to_dict() for c in self.checks]
        return data


@dataclass(slots=True)
class SystemStatus:
    supported: bool
    backend_mode: str
    filesystem: str
    root_subvolume: str | None
    snapshot_dir: str
    snapshot_count: int
    latest_snapshot: SnapshotInfo | None
    detected_helpers: list[str]
    grub_btrfs_ready: bool
    external_fallback: str | None
    distro: DistroInfo = field(default_factory=DistroInfo)
    external_snapshots: list[ExternalSnapshotInfo] = field(default_factory=list)
    message: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        if self.latest_snapshot is not None:
            data["latest_snapshot"] = self.latest_snapshot.to_dict()
        data["distro"] = self.distro.to_dict()
        data["external_snapshots"] = [s.to_dict() for s in self.external_snapshots]
        return data


@dataclass(slots=True)
class OperationResult:
    ok: bool
    action: str
    message: str
    snapshot: SnapshotInfo | None = None
    snapshot_name: str = ""
    steps: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        if self.snapshot is not None:
            data["snapshot"] = self.snapshot.to_dict()
        return data


@dataclass(slots=True)
class PruneResult:
    ok: bool
    kept_count: int
    deleted: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
