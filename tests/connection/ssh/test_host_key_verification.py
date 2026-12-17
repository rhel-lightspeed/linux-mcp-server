import pytest


@pytest.mark.parametrize(
    ("verify_host_keys", "use_custom_path", "expect_none", "expect_warning"),
    [
        (True, False, False, False),  # Default: uses ~/.ssh/known_hosts
        (True, True, False, False),  # Custom path used when verification enabled
        (False, False, True, True),  # Disabled: None + warning
        (False, True, True, True),  # Disabled overrides custom path
    ],
    ids=[
        "enabled_default_path",
        "enabled_custom_path",
        "disabled_logs_warning",
        "disabled_overrides_custom",
    ],
)
async def test_known_hosts_configuration(
    mocker,
    ssh_manager,
    mock_asyncssh_connect,
    tmp_path,
    caplog,
    verify_host_keys,
    use_custom_path,
    expect_none,
    expect_warning,
):
    """Test known_hosts is configured correctly based on verify_host_keys and path settings."""
    custom_path = tmp_path / "custom_known_hosts" if use_custom_path else None

    mocker.patch("linux_mcp_server.connection.ssh.CONFIG.verify_host_keys", verify_host_keys)
    mocker.patch("linux_mcp_server.connection.ssh.CONFIG.known_hosts_path", custom_path)
    mocker.patch("pathlib.Path.home", return_value=tmp_path)

    with caplog.at_level("WARNING"):
        await ssh_manager.get_connection("testhost")

    known_hosts = mock_asyncssh_connect.call_args.kwargs["known_hosts"]
    if expect_none:
        assert known_hosts is None
    elif use_custom_path:
        assert known_hosts == str(custom_path)
    else:
        assert known_hosts == str(tmp_path / ".ssh" / "known_hosts")

    if expect_warning:
        assert "host key verification disabled" in caplog.text.lower()
        assert "mitm" in caplog.text.lower()
    else:
        assert "mitm" not in caplog.text.lower()
