import os
import socket
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest


class AppDir:
    """A throwaway application folder that hotel is run against."""

    def __init__(self, root: Path):
        self.root = root

    def write(self, rel: str, text: str) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text))
        return path

    def env(self) -> dict:
        env = {
            key: value for key, value in os.environ.items()
            if not key.startswith(("HOTEL", "GIT_")) and key != "CLAUDE_PROJECT_DIR"
        }
        # So scripts that call `hotel` (git hooks) find the one under test.
        env["PATH"] = f"{Path(sys.executable).parent}{os.pathsep}{env.get('PATH', '')}"
        return env

    def hotel(self, *args: str, stdin: str | None = None, env: dict | None = None) -> subprocess.CompletedProcess:
        """Run the real command line, the way a person or an agent would."""
        return subprocess.run(
            [sys.executable, "-m", "hotel", *args],
            cwd=self.root, env={**self.env(), **(env or {})}, input=stdin,
            capture_output=True, text=True, timeout=120,
        )

    def git(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args],
            cwd=self.root, env=self.env(), capture_output=True, text=True, timeout=120,
        )


@pytest.fixture
def app(tmp_path: Path) -> AppDir:
    root = tmp_path / "demo-app"
    root.mkdir()
    return AppDir(root)


@pytest.fixture
def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]
