"""Storage and hardware tools."""

import os
import typing as t

from pathlib import Path

from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field
from pydantic.functional_validators import BeforeValidator

from linux_mcp_server.commands import CommandSpec
from linux_mcp_server.commands import get_command
from linux_mcp_server.config import CONFIG
from linux_mcp_server.models import BlockDevices
from linux_mcp_server.models import NodeEntry
from linux_mcp_server.models import StorageNodes
from linux_mcp_server.parsers import parse_directory_listing
from linux_mcp_server.parsers import parse_file_listing
from linux_mcp_server.server import mcp
from linux_mcp_server.utils import format_bytes
from linux_mcp_server.utils import StrEnum
from linux_mcp_server.utils.types import Host
from linux_mcp_server.utils.types import LOCALHOST
from linux_mcp_server.utils.validation import is_successful_output
from linux_mcp_server.utils.validation import validate_path


class OrderBy(StrEnum):
    SIZE = "size"
    NAME = "name"
    MODIFIED = "modified"


class SortBy(StrEnum):
    ASCENDING = "ascending"
    DESCENDING = "descending"


# Symlink target types each tool keeps, per the tool description; findutils 4.9 reports
# the target type of a broken link as "N", and broken links are listed by both tools.
DIRECTORIES_SYMLINK_TARGET_TYPES = {"d", "N"}
FILES_SYMLINK_TARGET_TYPES = {"f", "N"}


def attr_sorter(order_by: OrderBy):
    """Sort based on the given attribute in a case-insensitive manner"""

    def _attr_sorter(obj):
        try:
            return getattr(obj, order_by).casefold()
        except AttributeError:
            return getattr(obj, order_by)

    return _attr_sorter


async def _list_resources(
    path: Path,
    command: CommandSpec,
    symlinks_command: CommandSpec,
    symlink_target_types: set[str],
    order_by: OrderBy,
    sort: SortBy,
    top_n: int | None,
    host: Host,
    parser: t.Callable[[str, OrderBy], list[NodeEntry]],
):
    returncode, stdout, stderr = await command.run(host=host, path=path)

    # The du command will exit with code 1 even if it gets some valid results.
    # Only error in the case where we got non-zero exit code and no data in stdout.
    if returncode != 0 and not stdout:
        raise ToolError(f"Error running command: command failed with return code {returncode}: {stderr}")

    entries = parser(stdout, order_by)

    # A -L listing cannot tell a symlink from its target, so the symlinks among the entries are
    # identified by a separate pass that reports their target types; a pass that fails flags none.
    _, symlink_stdout, _ = await symlinks_command.run(host=host, path=path)
    symlink_targets: dict[str, str] = {}
    for line in symlink_stdout.splitlines():
        target, sep, name = line.partition("\t")
        if sep:
            symlink_targets[name] = target
    kept: list[NodeEntry] = []
    for entry in entries:
        target_type = symlink_targets.get(entry.name)
        if target_type is None:
            kept.append(entry)  # not a symlink; what the primary command found stands
        elif target_type in symlink_target_types:
            entry.is_symlink = True
            kept.append(entry)
    entries = kept

    reverse = sort == SortBy.DESCENDING
    entries = sorted(entries, key=attr_sorter(order_by), reverse=reverse)
    entries = entries[:top_n]

    return StorageNodes(nodes=entries)


@mcp.tool(
    title="List block devices",
    description="List block devices on the system",
    tags={"fixed", "devices", "storage"},
    annotations=ToolAnnotations(readOnlyHint=True),
)
async def list_block_devices(
    host: Host,
) -> BlockDevices:
    """List block devices.

    Retrieves all block devices (disks, partitions, LVM volumes) with their
    name, size, type, mount point, and filesystem information.
    """
    cmd = get_command("list_block_devices")
    returncode, stdout, stderr = await cmd.run(host=host)

    if not is_successful_output(returncode, stdout):
        raise ToolError(f"Unable to list block devices. lsblk command may not be available. {returncode}: {stderr}")

    return BlockDevices.model_validate_json(stdout)


@mcp.tool(
    title="List directories",
    description=(
        "List directories under a specified path with various sorting options. "
        "Symbolic links are followed and listed by target type (symlinks to directories here), "
        "broken ones included, including when the path itself is a symlink, and are marked "
        "with is_symlink."
    ),
    tags={"fixed", "directories", "filesystem", "storage"},
    annotations=ToolAnnotations(readOnlyHint=True),
)
async def list_directories(
    path: t.Annotated[
        Path,
        BeforeValidator(validate_path),
        Field(
            description="Absolute path to the directory to analyze",
            examples=["/var/log", "/etc", "/home", "/opt", "/tmp"],
        ),
    ],
    order_by: t.Annotated[OrderBy, "Sort order - 'size', 'name', or 'modified' (default: 'name')"] = OrderBy.NAME,
    sort: t.Annotated[SortBy, "Sort direction - 'ascending' or 'descending' (default: 'ascending')"] = SortBy.ASCENDING,
    top_n: t.Annotated[
        int | None,
        Field(
            description="Optional limit on number of directories to return (1-1000)",
            gt=0,
            le=1_000,
        ),
    ] = None,
    *,
    host: Host,
) -> StorageNodes:
    """List directories under a specified path.

    Retrieves subdirectories with names and the metadata used for ordering.
    Symlinks are followed and listed by target type: symlinks to directories
    here, symlinks to files in the file listing, broken symlinks in both.
    Size ordering lists what du reports: directories, symlinked ones included;
    other symlinks never get a du line.
    Results ordered by size include sizes in bytes. Results ordered by modification
    time include timestamps truncated to whole seconds with the target machine's
    timezone offset.
    Supports sorting and result limiting.
    """
    return await _list_resources(
        path=path,
        command=get_command(f"list_directories_{order_by}"),
        symlinks_command=get_command("list_symlinks"),
        symlink_target_types=DIRECTORIES_SYMLINK_TARGET_TYPES,
        order_by=order_by,
        sort=sort,
        top_n=top_n,
        host=host,
        parser=parse_directory_listing,
    )


@mcp.tool(
    title="List files",
    description=(
        "List files under a specified path with various sorting options. "
        "Symbolic links are followed and listed by target type (symlinks to files here), "
        "broken ones included, including when the path itself is a symlink, and are marked "
        "with is_symlink."
    ),
    tags={"fixed", "files", "filesystem", "storage"},
    annotations=ToolAnnotations(readOnlyHint=True),
)
async def list_files(
    path: t.Annotated[
        Path,
        BeforeValidator(validate_path),
        Field(
            description="Absolute path to the directory to analyze",
            examples=["/var/log", "/etc", "/home", "/opt", "/tmp"],
        ),
    ],
    order_by: t.Annotated[OrderBy, "Sort order - 'size', 'name', or 'modified' (default: 'name')"] = OrderBy.NAME,
    sort: t.Annotated[SortBy, "Sort direction - 'ascending' or 'descending' (default: 'ascending')"] = SortBy.ASCENDING,
    top_n: t.Annotated[
        int | None,
        Field(
            description="Optional limit on number of files to return (1-1000, only used with size ordering)",
            gt=0,
            le=1_000,
        ),
    ] = None,
    *,
    host: Host,
) -> StorageNodes:
    """List files under a specified path.

    Retrieves files with names and the metadata used for ordering.
    Symlinks are followed and listed by target type: symlinks to files here,
    symlinks to directories in the directory listing, broken symlinks in both;
    metadata of a symlinked entry is taken from its target, and symlinks are
    marked with is_symlink.
    Results ordered by size include sizes in bytes. Results ordered by modification
    time include timestamps truncated to whole seconds with the target machine's
    timezone offset.
    Useful for finding large or recently modified files.
    """
    return await _list_resources(
        path=path,
        command=get_command(f"list_files_{order_by}"),
        symlinks_command=get_command("list_symlinks"),
        symlink_target_types=FILES_SYMLINK_TARGET_TYPES,
        order_by=order_by,
        sort=sort,
        top_n=top_n,
        host=host,
        parser=parse_file_listing,
    )


@mcp.tool(
    title="Read file",
    description="Read the contents of a text file up to a safe size limit.",
    tags={"fixed", "files", "filesystem", "storage"},
    annotations=ToolAnnotations(readOnlyHint=True),
)
async def read_file(
    path: t.Annotated[
        Path,
        BeforeValidator(validate_path),
        Field(
            description="Absolute path to the file to read",
            examples=["/etc/hosts", "/etc/resolv.conf", "/etc/os-release", "/proc/cpuinfo"],
        ),
    ],
    host: Host,
) -> str:
    """Read the contents of a file.

    Retrieves the full contents of a text file when it fits within the
    configured safety limit. The path must be absolute, must refer to a
    regular file, and binary files may not display correctly.
    """
    limit = CONFIG.max_file_read_bytes
    limit_text = format_bytes(limit)

    if host == LOCALHOST:
        if not os.path.isfile(path):
            raise ToolError(f"Path is not a file: {path}")
        file_size = path.stat().st_size
        if file_size > limit:
            raise ToolError(f"File is too large ({format_bytes(file_size)} > {limit_text}): {path}")
    else:
        rc, out, _ = await get_command("read_file_size").run(host=host, path=path)
        if rc == 0:
            try:
                remote_size = int(out.strip())
                if remote_size > limit:
                    raise ToolError(f"File is too large ({format_bytes(remote_size)} > {limit_text}): {path}")
            except ValueError:
                pass

    cmd = get_command("read_file")
    returncode, stdout, stderr = await cmd.run_bytes(host=host, path=path, max_bytes=limit + 1)

    if returncode != 0:
        raise ToolError(f"Error running command: command failed with return code {returncode}: {stderr}")

    if len(stdout) > limit:
        raise ToolError(f"File is too large (> {limit_text}): {path}")

    return stdout.decode("utf-8", errors="replace")
