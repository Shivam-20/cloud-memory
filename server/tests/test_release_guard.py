"""Rollbacks must enforce the installed privacy protocol before switching."""
from pathlib import Path
import subprocess

import pytest

from memory_mcp.release_guard import check_release

ROOT = Path(__file__).resolve().parents[2]


def test_current_release_compatible():
    check_release(ROOT)


@pytest.mark.parametrize("value", [None, "0", "True", "'1'", "1.0", "1 if False else 0"])
def test_fails_closed_on_incompatible_or_bad_release(tmp_path, value):
    package = tmp_path / "server/memory_mcp"
    package.mkdir(parents=True)
    if value is not None:
        (package / "collaboration.py").write_text(f"PROTECTED_PROTOCOL = {value}\n")
    with pytest.raises(ValueError):
        check_release(tmp_path)


def test_oci_rollback_does_not_switch_symlink_or_restart(tmp_path):
    old = tmp_path / "old"
    old.mkdir()
    current = tmp_path / "current"
    current.symlink_to(ROOT)
    script = ROOT / "scripts/deploy-oci.sh"
    # Only load the functions, never execute deployment commands.
    functions = script.read_text().split("cmd_host_release()")[0]
    result = subprocess.run(
        ["bash", "-c", functions + """
        REPO_ROOT=$1
        MEMORY_OCI_CURRENT=$2
        run_maybe() { touch "$MEMORY_OCI_CURRENT.restarted"; }
        wait_ready() { return 0; }
        rollback_to "$3" || exit 2
        """, str(script), str(ROOT), str(current), str(old)],
        text=True, capture_output=True)
    assert result.returncode == 2, result.stderr
    assert current.resolve() == ROOT
    assert not (tmp_path / "current.restarted").exists()


def test_startup_refuses_incomplete_restore():
    import mongomock
    from memory_mcp.release_guard import check_startup

    db = mongomock.MongoClient().test
    check_startup(db)
    db.system_restore_journal.insert_one({"_id": "restore"})
    with pytest.raises(ValueError, match="restore"):
        check_startup(db)


def test_guard_install_dry_run_and_unsafe_paths():
    script = ROOT / "scripts/deploy-oci.sh"
    functions = script.read_text().split("cmd_host_release()")[0]
    command = functions + """
    MEMORY_DEPLOY_DRY_RUN=1
    MEMORY_OCI_CURRENT=$1
    install_release_guard
    """
    for path, valid in [("/opt/memory/current", True), ("/opt/%u/current", False),
                        ("/opt/evil\\nExecStart=/bin/false", False)]:
        result = subprocess.run(["bash", "-c", command, str(script), path],
                                capture_output=True, text=True)
        assert (result.returncode == 0) == valid
        if valid:
            assert "ExecStartPre" in result.stdout
            assert "--startup" in result.stdout
