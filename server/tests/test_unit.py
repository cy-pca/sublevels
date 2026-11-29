"""docs/MIGRATION_FROM_VERLIHUB.md G2: `sublevels unit`, the systemd unit for an install."""

import os
import shutil
import subprocess

import pytest

SERVER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_the_unit_names_this_install_and_is_valid(tmp_path):
    out = subprocess.run(["bash", os.path.join(SERVER, "bin", "sublevels"), "unit"],
                         capture_output=True, text=True, check=True).stdout
    assert f"ExecStart={SERVER}/bin/sublevels serve $SUBLEVELS_SERVE_ARGS" in out
    assert "AmbientCapabilities=CAP_NET_BIND_SERVICE" in out and "User=sublevels" in out
    assert "EnvironmentFile=/etc/sublevels/%i.env" in out and "@PREFIX@" not in out
    if shutil.which("systemd-analyze") is None:
        pytest.skip("no systemd-analyze")
    unit = tmp_path / "sublevels@.service"
    unit.write_text(out)
    r = subprocess.run(["systemd-analyze", "verify", str(unit)], capture_output=True, text=True,
                       cwd=tmp_path)
    assert r.returncode == 0, r.stderr
