import typing as t

from datetime import datetime
from pathlib import Path

from pydantic import AwareDatetime
from pydantic import BaseModel
from pydantic import Field
from pydantic import field_serializer


### Default factory functions ###
def field_length(field: str) -> t.Callable[[t.Any], int]:
    """Return the length of the given field"""

    def _field_length(data: t.Any) -> int:
        return len(data[field])

    return _field_length


### Network models ###
class NetworkConnection(BaseModel):
    """Parsed network connection from ss/netstat output."""

    protocol: str
    state: str
    local_address: str
    local_port: str
    remote_address: str
    remote_port: str
    process: str = ""


class ListeningPort(BaseModel):
    """Parsed listening port from ss/netstat output."""

    protocol: str
    local_address: str
    local_port: str
    process: str = ""


class NetworkInterface(BaseModel):
    """Parsed network interface information."""

    name: str
    status: str = ""
    addresses: list[str] = Field(default_factory=list)
    rx_bytes: int = 0
    tx_bytes: int = 0
    rx_packets: int = 0
    tx_packets: int = 0
    rx_errors: int = 0
    tx_errors: int = 0
    rx_dropped: int = 0
    tx_dropped: int = 0


### Process models ###
class ProcessInfo(BaseModel):
    """Parsed process information from ps output."""

    pid: int
    user: str
    cpu_percent: float
    mem_percent: float
    vsz: int
    rss: int
    tty: str
    stat: str
    start: str
    time: str
    command: str


### Memory models ###
class MemoryInfo(BaseModel):
    """Parsed memory information from free command."""

    total: int
    used: int
    free: int
    shared: int = 0
    buffers: int = 0
    cached: int = 0
    available: int = 0


class SwapInfo(BaseModel):
    """Parsed swap information from free command."""

    total: int
    used: int
    free: int


class SystemMemory(BaseModel):
    """Combined memory and swap information."""

    ram: MemoryInfo
    swap: SwapInfo | None = None


### System models ###
class PCPTimeRange(BaseModel):
    """Available time ranges for PCP historical data."""

    start: AwareDatetime
    end: AwareDatetime


class PCPSample(BaseModel):
    """One timestamped row of PCP metric values."""

    time: str
    metrics: dict[str, str]


class PCPMetricNode(BaseModel):
    """One line of a collapsed metric listing.

    Either a metric, or a namespace standing in for the metrics below it that
    were left unlisted.
    """

    name: str
    description: str = ""
    #: Metrics underneath this namespace, or None when the node is a metric itself.
    metric_count: int | None = None


class PCPStatus(BaseModel):
    """PCP availability and service status."""

    installed: bool = False
    missing_commands: list[str] = Field(
        default_factory=list,
        description=(
            "Required PCP commands that are not installed. On Fedora/RHEL, pmlogger is shipped by the 'pcp' "
            "package and pmrep by 'pcp-system-tools'."
        ),
    )
    pmcd_running: bool = False
    pmlogger_running: bool = False
    available_time_ranges: list[PCPTimeRange] | None = None
    #: Set only when PCP is installed, to point the caller at the metric catalog
    #: at the moment it learns the PCP tools are usable.
    metrics_guide: str | None = None


class SystemInfo(BaseModel):
    """Parsed system information."""

    hostname: str = ""
    os_name: str = ""
    os_version: str = ""
    kernel: str = ""
    arch: str = ""
    uptime: str = ""
    boot_time: str = ""
    pcp: PCPStatus = Field(default_factory=PCPStatus)


class CpuInfo(BaseModel):
    """Parsed CPU information."""

    model: str = ""
    logical_cores: int = 0
    physical_cores: int = 0
    frequency_mhz: float = 0.0
    load_avg_1m: float = 0.0
    load_avg_5m: float = 0.0
    load_avg_15m: float = 0.0
    cpu_line: str = ""


class FilesystemInfo(BaseModel):
    """Individual filesystem entry from findmnt output."""

    source: str | None = ""
    fstype: str | None = ""
    size: str | None = ""
    used: str | None = ""
    avail: str | None = ""
    use_percent: str | None = Field(default="", alias="use%")
    target: str | None = ""

    model_config = {"populate_by_name": True}


class DiskUsage(BaseModel):
    """Disk usage information from findmnt --df --json."""

    filesystems: list[FilesystemInfo] = Field(default_factory=list)


### Storage models ###
class BlockDevice(BaseModel):
    name: str
    size: str
    type: str
    mountpoint: str | None = None
    fstype: str | None = None
    model: str | None = None
    children: list["BlockDevice"] = []


class BlockDevices(BaseModel):
    block_devices: list[BlockDevice] = Field(alias="blockdevices")
    total: int = Field(default_factory=field_length("block_devices"))


class NodeEntry(BaseModel):
    """A node entry model that is used by both directories and files listing."""

    size: int | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="Size in bytes, included only when ordering by size",
    )
    modified: AwareDatetime | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="Modification time",
    )
    is_symlink: bool | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="True for entries that are symbolic links; omitted for all others",
    )
    name: str = ""

    @field_serializer("modified", when_used="json-unless-none")
    def serialize_modified(self, value: datetime) -> datetime:
        """Truncate microseconds for JSON output; we parse full-precision datetimes from command output for sorting."""
        return value.replace(microsecond=0)


class StorageNodes(BaseModel):
    nodes: list[NodeEntry]
    total: int = Field(default_factory=field_length("nodes"))


### Log models ###
class LogEntries(BaseModel):
    entries: list[str]
    unit: str = ""
    path: Path | None = None
    lines_count: int = Field(default_factory=field_length("entries"))

    @field_serializer("unit", "path")
    def serialize_empty_as_null(self, value: str | Path | None) -> str | None:
        return str(value) if value else None
