import os
import sys

from pathlib import Path

import pytest

from fastmcp.client import Client
from fastmcp.exceptions import ToolError

from linux_mcp_server.tools.storage import OrderBy


@pytest.mark.skipif(sys.platform != "linux", reason="requires GNU version of coreutils/findutils")
async def test_list_directories(setup_test_paths, mcp_client, tmp_path):
    dir_specs = [
        ("alpha", 100, 1000.0),
        ("beta", 200, 2000.0),
        ("gamma", 300, 3000.0),
    ]
    expected_names = setup_test_paths(dir_specs)

    result = await mcp_client.call_tool(
        "list_directories", arguments={"host": "localhost", "path": str(tmp_path), "order_by": "name"}
    )
    content = result.structured_content
    assert all(set(node) == {"name"} for node in content["nodes"])
    names = [dir["name"] for dir in content["nodes"]]
    positions = {dir["name"]: id for id, dir in enumerate(content["nodes"])}

    assert names == expected_names, "Did not find all expected names"

    alpha_pos = positions["alpha"]
    beta_pos = positions["beta"]
    gamma_pos = positions["gamma"]
    assert alpha_pos < beta_pos < gamma_pos


@pytest.mark.skipif(sys.platform != "linux", reason="requires GNU version of coreutils/findutils")
async def test_list_directories_by_size(setup_test_paths, mcp_client, tmp_path):
    dir_specs = [
        ("small", 100, 1000.0),
        ("large", 300, 3000.0),
        ("medium", 200, 2000.0),
    ]
    setup_test_paths(dir_specs)

    result = await mcp_client.call_tool(
        "list_directories", arguments={"host": "localhost", "path": str(tmp_path), "order_by": "size"}
    )
    content = result.structured_content
    assert all(set(node) == {"name", "size"} for node in content["nodes"])
    names = [dir["name"] for dir in content["nodes"]]

    assert content["total"] == len(dir_specs)
    assert names == ["small", "medium", "large"]


@pytest.mark.skipif(sys.platform != "linux", reason="requires GNU version of coreutils/findutils")
@pytest.mark.parametrize(
    ("dir_specs", "order_by", "expected_order"),
    [
        pytest.param(
            [("alpha", 100, 1000.0), ("beta", 200, 2000.0), ("gamma", 300, 3000.0)],
            OrderBy.NAME,
            ["gamma", "beta", "alpha"],
            id="name_descending",
        ),
        pytest.param(
            [("small", 100, 1000.0), ("medium", 200, 2000.0), ("large", 300, 3000.0)],
            OrderBy.SIZE,
            ["large", "medium", "small"],
            id="size_descending",
        ),
        pytest.param(
            [("oldest", 100, 1000.0), ("middle", 200, 2000.0), ("newest", 300, 3000.0)],
            OrderBy.MODIFIED,
            ["newest", "middle", "oldest"],
            id="modified_descending",
        ),
    ],
)
async def test_list_directories_descending(setup_test_paths, dir_specs, order_by, expected_order, mcp_client, tmp_path):
    setup_test_paths(dir_specs)

    result = await mcp_client.call_tool(
        "list_directories",
        arguments={"host": "localhost", "path": str(tmp_path), "order_by": order_by, "sort": "descending"},
    )
    content = result.structured_content
    names = [dir["name"] for dir in content["nodes"]]
    positions = {dir["name"]: id for id, dir in enumerate(content["nodes"])}

    assert names == expected_order
    assert positions[expected_order[0]] < positions[expected_order[1]] < positions[expected_order[2]]


@pytest.mark.skipif(sys.platform != "linux", reason="requires GNU version of coreutils/findutils")
@pytest.mark.parametrize("order", ("size", "modified", "name"))
async def test_list_directories_with_top_n(setup_test_paths, mcp_client, order, tmp_path):
    dir_specs = [
        ("alpha", 100, 1000.0),
        ("beta", 200, 2000.0),
        ("gamma", 300, 3000.0),
    ]
    setup_test_paths(dir_specs)

    result = await mcp_client.call_tool(
        "list_directories", arguments={"host": "localhost", "path": str(tmp_path), "order_by": order, "top_n": 2}
    )

    assert result.structured_content["total"] == 2


@pytest.mark.skipif(sys.platform != "linux", reason="requires GNU version of coreutils/findutils")
async def test_list_directories_nonexistent_path(tmp_path, mcp_client):
    nonexistent = tmp_path / "nonexistent"

    with pytest.raises(ToolError, match="Error running command: command failed with return code 1"):
        await mcp_client.call_tool("list_directories", arguments={"host": "localhost", "path": str(nonexistent)})


@pytest.mark.skipif(sys.platform != "linux", reason="requires GNU version of coreutils/findutils")
async def test_list_directories_restricted_path(restricted_path, mcp_client):
    with pytest.raises(ToolError) as exc_info:
        await mcp_client.call_tool("list_directories", arguments={"host": "localhost", "path": str(restricted_path)})

    assert "Error running command: command failed with return code 1" in str(exc_info.value)


async def test_list_directories_remote(mock_execute_with_fallback, mcp_client):
    mock_execute_with_fallback.return_value = (0, "alpha\nbeta\ngamma", "")

    result = await mcp_client.call_tool("list_directories", arguments={"path": "/remote/path", "host": "remote.host"})
    result_text = result.content[0].text

    assert "alpha" in result_text
    assert "beta" in result_text
    assert "gamma" in result_text
    assert "is_symlink" not in result_text, "the mocked output has no target-type column"

    assert mock_execute_with_fallback.call_count == 2, "the listing command and the symlink pass"
    call_kwargs = mock_execute_with_fallback.call_args_list[0][1]
    assert call_kwargs["host"] == "remote.host"


@pytest.mark.skipif(sys.platform != "linux", reason="requires GNU find")
@pytest.mark.parametrize("tool_name", ["list_directories", "list_files"])
async def test_modified_timestamp(
    tool_name: str,
    mcp_client: Client,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Return whole-second timestamps in the target's timezone."""
    # Set TZ for the child command without changing the server's timezone.
    monkeypatch.setenv("TZ", "Asia/Kathmandu")
    node = tmp_path / "alpha"
    if tool_name == "list_directories":
        node.mkdir()
    else:
        node.touch()
    os.utime(node, (1700000000.75, 1700000000.75))

    result = await mcp_client.call_tool(tool_name, {"host": "localhost", "path": str(tmp_path), "order_by": "modified"})

    assert result.structured_content == {
        "nodes": [{"name": "alpha", "modified": "2023-11-15T03:58:20+05:45"}],
        "total": 1,
    }


@pytest.mark.skipif(sys.platform != "linux", reason="requires GNU find")
@pytest.mark.parametrize(
    ("order_by", "expected"),
    [
        pytest.param("name", ["broken_link", "link_to_dir", "real_dir"], id="name"),
        pytest.param("modified", ["broken_link", "link_to_dir", "real_dir"], id="modified"),
        # du lists directories only, symlinked ones included; symlinks to files and broken
        # links never get a du line, so the target-type filter has nothing to keep there.
        pytest.param("size", ["link_to_dir", "real_dir"], id="size"),
    ],
)
async def test_list_directories_includes_symlinks(order_by, expected, mcp_client, tmp_path):
    """Symlinks to directories and broken symlinks must appear in directory listings on GNU find."""
    (tmp_path / "real_dir").mkdir()
    (tmp_path / "real_dir" / "content.txt").write_text("x" * 100)
    (tmp_path / "plain_file.txt").touch()
    # Link to a separate directory: du silently deduplicates the second visit to the same inode.
    target = tmp_path.parent / f"{tmp_path.name}_target"
    target.mkdir()
    (target / "content.txt").write_text("x" * 200)
    os.symlink(str(target), tmp_path / "link_to_dir")
    os.symlink("plain_file.txt", tmp_path / "link_to_file")
    os.symlink("/nonexistent-target", tmp_path / "broken_link")

    result = await mcp_client.call_tool(
        "list_directories", arguments={"host": "localhost", "path": str(tmp_path), "order_by": order_by}
    )
    nodes = {node["name"]: node for node in result.structured_content["nodes"]}

    assert sorted(nodes) == expected
    assert "link_to_file" not in nodes, "a symlink to a file belongs to list_files"
    for name in nodes:
        listed_symlink = name in {"broken_link", "link_to_dir"}
        assert (nodes[name].get("is_symlink") is True) == listed_symlink


@pytest.mark.skipif(sys.platform != "linux", reason="requires GNU find")
async def test_list_directories_through_symlinked_path(mcp_client, tmp_path):
    """A start path that is a symlink must still list the contents of its target directory."""
    real = tmp_path / "real"
    real.mkdir()
    (real / "subdir").mkdir()
    os.symlink("real", tmp_path / "link")

    result = await mcp_client.call_tool(
        "list_directories", arguments={"host": "localhost", "path": str(tmp_path / "link")}
    )

    assert [node["name"] for node in result.structured_content["nodes"]] == ["subdir"]
    assert "is_symlink" not in result.structured_content["nodes"][0], "the target's own directory is not a symlink"
