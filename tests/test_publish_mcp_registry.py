import json

from pathlib import Path

import pytest

from pytest_mock import MockerFixture

from scripts import publish_mcp_registry


@pytest.mark.parametrize("github_ref", ["refs/tags/1.9.0", "refs/tags/v1.9.0"])
def test_release_tag_sets_registry_and_package_versions(
    github_ref: str, monkeypatch: pytest.MonkeyPatch, mocker: MockerFixture, tmp_path: Path
) -> None:
    template = Path(__file__).resolve().parents[1] / "server.json"
    (tmp_path / "server.json").write_text(template.read_text())
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_REF", github_ref)
    mocker.patch.object(publish_mcp_registry, "download_publisher", autospec=True)
    command = mocker.patch.object(publish_mcp_registry, "run_command", autospec=True)

    publish_mcp_registry.main()

    data = json.loads((tmp_path / "server.json").read_text())
    assert data["version"] == "1.9.0"
    assert data["packages"][0]["version"] == "1.9.0"
    assert command.call_count == 2


@pytest.mark.parametrize("github_ref", ["refs/tags/", "refs/tags/v"])
def test_empty_release_tag_is_rejected_before_publishing(
    github_ref: str, monkeypatch: pytest.MonkeyPatch, mocker: MockerFixture, tmp_path: Path
) -> None:
    template = Path(__file__).resolve().parents[1] / "server.json"
    (tmp_path / "server.json").write_text(template.read_text())
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_REF", github_ref)
    download = mocker.patch.object(publish_mcp_registry, "download_publisher", autospec=True)
    command = mocker.patch.object(publish_mcp_registry, "run_command", autospec=True)

    with pytest.raises(SystemExit, match="Could not extract version from GITHUB_REF"):
        publish_mcp_registry.main()

    download.assert_not_called()
    command.assert_not_called()
