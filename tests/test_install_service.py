import os
from pathlib import Path
from unittest.mock import patch

import pytest

import install_service


def test_install_creates_user_unit_without_starting_or_overwriting(tmp_path):
    with (patch.dict(os.environ, {"XDG_CONFIG_HOME": str(tmp_path)}),
          patch.object(install_service.shutil, "which", side_effect=lambda name: f"/usr/bin/{name}"),
          patch.object(install_service.subprocess, "run") as run):
        install_service.main()
        unit = tmp_path / "systemd/user/asmr-web.service"
        content = unit.read_text()
        assert f'WorkingDirectory={Path(install_service.__file__).resolve().parent}' in content
        assert 'ExecStart="/usr/bin/uv" run --no-sync python -m src.asmr_web' in content
        assert f'EnvironmentFile="{Path(install_service.__file__).resolve().parent}/.env"' in content
        assert [call.args[0][2] for call in run.call_args_list] == ["daemon-reload", "enable"]
        with pytest.raises(SystemExit, match="不会覆盖"):
            install_service.main()
        assert unit.read_text() == content


def test_systemd_quote_escapes_unit_syntax():
    assert install_service.systemd_quote('a %b "c"\\d') == '"a %%b \\"c\\"\\\\d"'
