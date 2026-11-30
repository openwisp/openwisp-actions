"""Check APT cache setup without changing the host configuration."""

import subprocess
from pathlib import Path

import yaml

SCRIPT = Path(__file__).resolve().parents[1] / "setup.sh"


def test_configures_cache_outside_apt_cleanup_directory(tmp_path):
    sudo = tmp_path / "sudo"
    sudo.write_text(
        '#!/bin/sh\n[ "$1" = tee ] && [ "$2" = /etc/apt/apt.conf.d/99-openwisp-cache ] || exit 1\n'
        'tee "$TEST_OUTPUT"\n'
    )
    sudo.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    output = tmp_path / "apt.conf"
    result = subprocess.run(
        ["bash", str(SCRIPT)],
        env={
            "PATH": f"{tmp_path}:/usr/bin:/bin",
            "HOME": str(home),
            "TEST_OUTPUT": str(output),
        },
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert (home / ".cache/apt-ci/archives/partial").is_dir()
    config = output.read_text()
    assert f'Dir::Cache::archives "{home}/.cache/apt-ci/archives/";' in config


def test_only_ci_can_save_cached_archives():
    action = yaml.safe_load((SCRIPT.parent / "action.yml").read_text())
    steps = {step["name"]: step for step in action["runs"]["steps"]}
    save = steps["Save APT archives from CI"]
    restore = steps["Restore APT archives"]
    assert save["if"] == "inputs.mode == 'save'"
    assert restore["if"] == "inputs.mode == 'restore'"
    assert steps["Verify restored APT archives"]["if"] == restore["if"]
    assert steps["Configure APT archive directory"]["if"] == "inputs.mode != 'save'"
    assert save["uses"].startswith("actions/cache/save@")
    assert restore["uses"].startswith("actions/cache/restore@")
    assert save["with"]["path"] == restore["with"]["path"]
    assert save["with"]["key"] == restore["with"]["key"]


def test_rejects_paths_that_cannot_be_written_to_apt_configuration(tmp_path):
    for home in (tmp_path / 'bad"path', tmp_path / ".." / "other"):
        result = subprocess.run(
            ["bash", str(SCRIPT)],
            env={"PATH": "/usr/bin:/bin", "HOME": str(home)},
            capture_output=True,
            text=True,
        )
        assert result.returncode != 0
        assert "Invalid APT cache path" in result.stderr


def test_keeps_downloads_for_both_apt_frontends(tmp_path):
    sudo = tmp_path / "sudo"
    sudo.write_text('#!/bin/sh\ncat >"$TEST_OUTPUT"\n')
    sudo.chmod(0o755)
    output = tmp_path / "apt.conf"
    subprocess.run(
        ["bash", str(SCRIPT)],
        env={
            "PATH": f"{tmp_path}:/usr/bin:/bin",
            "HOME": str(tmp_path),
            "TEST_OUTPUT": str(output),
        },
        check=True,
    )
    # Load the fixture before APT selects the frontend's configuration subtree.
    output.write_text(
        'Dir::Etc::parts "/dev/null";\nDir::Etc::main "/dev/null";\n'
        + 'Binary::apt::APT::Keep-Downloaded-Packages "false";\n'
        + 'Binary::apt-get::APT::Keep-Downloaded-Packages "false";\n'
        + output.read_text()
    )
    for binary in ("apt", "apt-get"):
        result = subprocess.run(
            [
                "bash",
                "-c",
                'exec -a "$1" /usr/bin/apt-config shell KEEP APT::Keep-Downloaded-Packages',
                "check-retention",
                binary,
            ],
            env={"PATH": "/usr/bin:/bin", "APT_CONFIG": str(output)},
            capture_output=True,
            text=True,
            check=True,
        )
        assert result.stdout.strip() == "KEEP='true'"
