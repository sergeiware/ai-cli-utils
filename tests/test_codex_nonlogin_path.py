"""A detached launch must find a user-installed Codex without a login shell."""

import os
import shutil
import subprocess
import time
from unittest.mock import patch

import pytest
from launch_naming import stub_identity
from process_ownership import owned_process
from test_session_launch_shell_resolution import _clean_bin, _launch_kwargs

from ai_cli.session_launch.launch import _do_session_launch


@pytest.mark.real_tmux
@pytest.mark.skipif(
    os.name != "posix" or not shutil.which("tmux") or not shutil.which("timeout"), reason="needs POSIX tmux and timeout"
)
@pytest.mark.parametrize("choice", ["user", "path", "absent"])
def test_given_nonlogin_path_when_detached_codex_launches_then_expected_executable_runs(
    tmp_path, monkeypatch, capsys, choice
):
    timeout = shutil.which("timeout")
    home = tmp_path / "home"
    local_bin = home / ".local" / "bin"
    local_bin.mkdir(parents=True)
    clean_bin = _clean_bin(tmp_path)
    marker = tmp_path / "ran"
    for directory, label in [(local_bin, "user"), (clean_bin, "path")]:
        if choice == "absent" or (label == "path" and choice == "user"):
            continue
        binary = directory / "codex"
        binary.write_text(f"#!/bin/sh\necho {label} > '{marker}'\n")
        binary.chmod(0o755)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("PATH", str(clean_bin))
    monkeypatch.chdir(tmp_path)
    socket = tmp_path / "tmux.sock"
    tmux = str(clean_bin / "tmux")
    original_run = subprocess.run
    server_cmd = [timeout, "--foreground", "60", tmux, "-D", "-S", str(socket)]
    with owned_process(server_cmd, cwd=tmp_path, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as server:
        for _ in range(100):
            if socket.exists():
                break
            if server.poll() is not None:
                pytest.fail("foreground tmux server exited before opening its socket")
            time.sleep(0.05)
        assert socket.exists(), "foreground tmux server did not open its socket"

        def run(cmd, *args, **kwargs):
            if isinstance(cmd, (list, tuple)) and cmd and cmd[0] == "tmux":
                cmd = [tmux, "-S", str(socket), *cmd[1:]]
            return original_run(cmd, *args, **kwargs)

        kwargs = _launch_kwargs("1")
        kwargs.update(engine="cx", detached=True, attach=False)
        try:
            with (
                patch("ai_cli.main.subprocess.run", side_effect=run),
                patch("ai_cli.main.get_xdg_state_home", return_value=tmp_path / "state"),
                patch("ai_cli.config.validate_registry_completeness", return_value=True),
                patch("ai_cli.session.cleanup_stale_sessions"),
                patch("ai_cli.config.get_current_project_name", return_value="myproject"),
                patch("ai_cli.iterm2._load_iterm2_config", return_value={}),
                patch("ai_cli.iterm2._assign_iterm2_color_slot", return_value=None),
                patch("ai_cli.iterm2._emit_iterm2_profile_setup"),
                patch("ai_cli.iterm2._configure_tmux_for_iterm2"),
                patch("ai_cli.session_script.get_engine_script", return_value="codex\nsleep 10\n"),
                patch("ai_cli.session._resolve_is_remote", return_value=False),
                stub_identity("cx", "myproject-test-1"),
            ):
                if choice == "absent":
                    with pytest.raises(SystemExit) as exited:
                        _do_session_launch(**kwargs)
                    assert exited.value.code == 1
                    assert "codex executable not found on PATH" in capsys.readouterr().err
                    assert not marker.exists()
                    return
                _do_session_launch(**kwargs)
            for _ in range(100):
                if marker.exists():
                    break
                time.sleep(0.05)
            assert marker.exists(), "Codex never ran in the detached pane"
            assert marker.read_text().strip() == choice
        finally:
            original_run([tmux, "-S", str(socket), "kill-server"], capture_output=True, check=False)
