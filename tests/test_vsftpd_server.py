import json
import logging
import os
import stat
from pathlib import Path

import pytest

import mirror.config
import mirror.event
import mirror.plugin

import mirror_plugin_vsftpd_server as plug


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def test_render_vsftpd_line_bool_true():
    assert plug.render_vsftpd_line("anonymous_enable", True) == "anonymous_enable=YES"


def test_render_vsftpd_line_bool_false():
    assert plug.render_vsftpd_line("anonymous_enable", False) == "anonymous_enable=NO"


def test_render_vsftpd_line_int():
    assert plug.render_vsftpd_line("max_clients", 200) == "max_clients=200"


def test_render_vsftpd_line_str_verbatim():
    assert plug.render_vsftpd_line("ftpd_banner", "Welcome") == "ftpd_banner=Welcome"


def test_render_vsftpd_line_str_empty():
    assert plug.render_vsftpd_line("ftpd_banner", "") == "ftpd_banner="


def test_render_vsftpd_conf_preserves_insertion_order():
    directives = {
        "anonymous_enable": True,
        "local_enable": False,
        "write_enable": False,
        "anon_root": "/mirror",
        "max_clients": 200,
        "ftpd_banner": "Welcome to KAIST FTP",
    }
    expected = "\n".join([
        plug.HEADER_LINE,
        "anonymous_enable=YES",
        "local_enable=NO",
        "write_enable=NO",
        "anon_root=/mirror",
        "max_clients=200",
        "ftpd_banner=Welcome to KAIST FTP",
    ]) + "\n"
    assert plug.render_vsftpd_conf(directives) == expected


def test_render_vsftpd_conf_empty_dict():
    assert plug.render_vsftpd_conf({}) == plug.HEADER_LINE + "\n"


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_key", [
    "Anonymous_Enable",
    "max-clients",
    "",
    "has space",
    123,
])
def test_render_vsftpd_line_rejects_invalid_key(bad_key):
    with pytest.raises(ValueError):
        plug.render_vsftpd_line(bad_key, True)


@pytest.mark.parametrize("bad_value", [1.5, None, [], {}])
def test_render_vsftpd_line_rejects_invalid_value_types(bad_value):
    with pytest.raises(ValueError):
        plug.render_vsftpd_line("max_clients", bad_value)


@pytest.mark.parametrize("bad_str", ["a\nb", "a\rb"])
def test_render_vsftpd_line_rejects_newline_in_value(bad_str):
    with pytest.raises(ValueError):
        plug.render_vsftpd_line("ftpd_banner", bad_str)


# ---------------------------------------------------------------------------
# Path resolution
# ---------------------------------------------------------------------------


def test_resolve_config_path_default(monkeypatch, tmp_path):
    monkeypatch.setattr(mirror.config, "CONFIG_PATH", tmp_path / "config.json", raising=False)
    assert plug.resolve_config_path({}) == tmp_path / "vsftpd.json"


def test_resolve_config_path_override():
    result = plug.resolve_config_path({"config_path": "/somewhere/v.json"})
    assert result == Path("/somewhere/v.json")


def test_resolve_output_path_default():
    assert plug.resolve_output_path({}) == Path("/etc/vsftpd.conf")


def test_resolve_output_path_override():
    assert plug.resolve_output_path({"output_path": "/tmp/out.conf"}) == Path("/tmp/out.conf")


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------


def test_load_vsftpd_config_returns_directives_in_order(tmp_path):
    directives = {
        "anonymous_enable": True,
        "local_enable": False,
        "max_clients": 200,
    }
    path = tmp_path / "vsftpd.json"
    path.write_text(json.dumps(directives), encoding="utf-8")
    result = plug.load_vsftpd_config(path)
    assert result == directives
    assert list(result.keys()) == list(directives.keys())


def test_load_vsftpd_config_missing_file_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        plug.load_vsftpd_config(tmp_path / "nonexistent.json")


def test_load_vsftpd_config_malformed_json_raises_value_error(tmp_path):
    path = tmp_path / "vsftpd.json"
    path.write_text("{ not json", encoding="utf-8")
    with pytest.raises(ValueError) as exc_info:
        plug.load_vsftpd_config(path)
    assert str(path) in str(exc_info.value)


def test_load_vsftpd_config_non_dict_top_level_raises_value_error(tmp_path):
    path = tmp_path / "vsftpd.json"
    path.write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(ValueError):
        plug.load_vsftpd_config(path)


# ---------------------------------------------------------------------------
# Atomic write
# ---------------------------------------------------------------------------


def test_write_vsftpd_conf_creates_file_with_mode_0600(tmp_path):
    path = tmp_path / "vsftpd.conf"
    content = plug.render_vsftpd_conf({"anonymous_enable": False})
    plug.write_vsftpd_conf(content, path)
    assert path.read_text(encoding="utf-8") == content
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


def test_write_vsftpd_conf_replaces_existing_file(tmp_path):
    path = tmp_path / "vsftpd.conf"
    path.write_text("old content", encoding="utf-8")
    new_content = plug.render_vsftpd_conf({"local_enable": True})
    plug.write_vsftpd_conf(new_content, path)
    assert path.read_text(encoding="utf-8") == new_content
    assert list(tmp_path.glob("*.tmp")) == []


def test_write_vsftpd_conf_cleans_temp_file_on_failure(monkeypatch, tmp_path):
    path = tmp_path / "vsftpd.conf"

    def failing_replace(src, dst):
        raise OSError("simulated failure")

    monkeypatch.setattr("mirror_plugin_vsftpd_server.os.replace", failing_replace)
    with pytest.raises(OSError):
        plug.write_vsftpd_conf("some content\n", path)
    assert list(tmp_path.glob("*.tmp")) == []


def test_write_vsftpd_conf_missing_directory_raises(tmp_path):
    path = tmp_path / "nope" / "vsftpd.conf"
    with pytest.raises(OSError):
        plug.write_vsftpd_conf("content\n", path)


# ---------------------------------------------------------------------------
# Listener end-to-end
# ---------------------------------------------------------------------------


_SIX_KEY_DIRECTIVES = {
    "anonymous_enable": True,
    "local_enable": False,
    "write_enable": False,
    "anon_root": "/mirror",
    "max_clients": 200,
    "ftpd_banner": "Welcome to KAIST FTP",
}

_SIX_KEY_EXPECTED = "\n".join([
    plug.HEADER_LINE,
    "anonymous_enable=YES",
    "local_enable=NO",
    "write_enable=NO",
    "anon_root=/mirror",
    "max_clients=200",
    "ftpd_banner=Welcome to KAIST FTP",
]) + "\n"


def test_apply_vsftpd_config_end_to_end(monkeypatch, tmp_path):
    config_path = tmp_path / "vsftpd.json"
    output_path = tmp_path / "vsftpd.conf"
    config_path.write_text(json.dumps(_SIX_KEY_DIRECTIVES), encoding="utf-8")

    monkeypatch.setattr(
        mirror.plugin,
        "get_config",
        lambda name: {
            "config_path": str(config_path),
            "output_path": str(output_path),
        },
    )

    plug.setup()
    try:
        mirror.event.post_event("MASTER.INIT.POST", wait=True)
        assert output_path.read_text(encoding="utf-8") == _SIX_KEY_EXPECTED
    finally:
        mirror.event.off("MASTER.INIT.POST", plug.apply_vsftpd_config)


def test_apply_vsftpd_config_uses_default_config_path(monkeypatch, tmp_path):
    monkeypatch.setattr(mirror.config, "CONFIG_PATH", tmp_path / "config.json", raising=False)
    config_path = tmp_path / "vsftpd.json"
    output_path = tmp_path / "vsftpd.conf"
    config_path.write_text(json.dumps(_SIX_KEY_DIRECTIVES), encoding="utf-8")

    monkeypatch.setattr(
        mirror.plugin,
        "get_config",
        lambda name: {"output_path": str(output_path)},
    )

    plug.apply_vsftpd_config()
    assert output_path.read_text(encoding="utf-8") == _SIX_KEY_EXPECTED


def test_apply_vsftpd_config_missing_json_logs_error_and_skips(monkeypatch, tmp_path, caplog):
    output_path = tmp_path / "vsftpd.conf"

    monkeypatch.setattr(
        mirror.plugin,
        "get_config",
        lambda name: {
            "config_path": str(tmp_path / "nonexistent.json"),
            "output_path": str(output_path),
        },
    )

    with caplog.at_level(logging.ERROR, logger="mirror"):
        plug.apply_vsftpd_config()

    assert not output_path.exists()
    assert any("vsftpd-server" in record.message for record in caplog.records)


def test_apply_vsftpd_config_invalid_directive_keeps_existing_output(monkeypatch, tmp_path, caplog):
    output_path = tmp_path / "vsftpd.conf"
    sentinel = "sentinel content\n"
    output_path.write_text(sentinel, encoding="utf-8")

    config_path = tmp_path / "vsftpd.json"
    config_path.write_text(json.dumps({"max_clients": 1.5}), encoding="utf-8")

    monkeypatch.setattr(
        mirror.plugin,
        "get_config",
        lambda name: {
            "config_path": str(config_path),
            "output_path": str(output_path),
        },
    )

    with caplog.at_level(logging.ERROR, logger="mirror"):
        plug.apply_vsftpd_config()

    assert output_path.read_text(encoding="utf-8") == sentinel
    assert any("vsftpd-server" in record.message for record in caplog.records)


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def test_plugin_returns_event_record():
    record = plug.plugin()
    assert record.name == "vsftpd-server"
    assert record.type == "event"
    assert record.setup is plug.setup
