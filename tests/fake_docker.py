import stat
from pathlib import Path

import pytest

FAKE_DOCKER = """#!/bin/sh
here=$(dirname "$0")
echo "$@" >> "$here/calls"
case "$1" in
  version)
    if [ -f "$here/server_down" ]; then
      echo "Cannot connect to the Docker daemon at unix:///nowhere" >&2
      exit 1
    fi
    echo 29.0.0
    ;;
  image)
    if [ -f "$here/image_missing" ]; then
      echo "Error: No such image" >&2
      exit 1
    fi
    echo sha256:abc123
    ;;
  pull)
    if [ -f "$here/pull_fails" ]; then
      echo "manifest unknown" >&2
      exit 1
    fi
    rm -f "$here/image_missing"
    ;;
  run)
    env > "$here/run_env"
    case "$(cat "$here/run_mode")" in
      json) printf '{"ok": true}'; echo "warning" >&2 ;;
      fail) echo "boom" >&2; exit 3 ;;
      flood) head -c 5000 /dev/zero | tr '\\0' x ;;
      flood_then_sleep)
        head -c 5000 /dev/zero | tr '\\0' x
        echo $$ > "$here/pid"
        exec sleep 30
        ;;
      sleep) echo $$ > "$here/pid"; exec sleep 30 ;;
      lose_image) touch "$here/image_missing"; printf '{}' ;;
    esac
    ;;
  kill)
    if [ -f "$here/kill_hangs" ]; then exec sleep 30; fi
    if [ -f "$here/kill_fails" ]; then echo "cannot kill" >&2; exit 1; fi
    kill "$(cat "$here/pid")"
    ;;
  ps)
    if [ -f "$here/kill_fails" ]; then echo deadbeef; fi
    ;;
esac
"""


class FakeDocker:
    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def set_mode(self, mode: str) -> None:
        (self.directory / "run_mode").write_text(mode)

    def touch(self, name: str) -> None:
        (self.directory / name).touch()

    def calls(self) -> list[list[str]]:
        path = self.directory / "calls"
        if not path.exists():
            return []
        return [line.split() for line in path.read_text().splitlines()]

    def child_environment(self) -> dict[str, str]:
        lines = (self.directory / "run_env").read_text().splitlines()
        return dict(line.split("=", 1) for line in lines)


def install_fake_docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeDocker:
    directory = tmp_path / "bin"
    directory.mkdir()
    script = directory / "docker"
    script.write_text(FAKE_DOCKER)
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{directory}:/usr/bin:/bin")
    fake = FakeDocker(directory)
    fake.set_mode("json")
    return fake
