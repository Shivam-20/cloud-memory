import pytest
import typer
from typer.testing import CliRunner

from memory_mcp import capture


@pytest.fixture
def cli(monkeypatch):
    app = typer.Typer()

    @app.command()
    def other():
        pass

    capture.register_cli(app, None)
    monkeypatch.setenv("MEMORY_CAPTURE_TOKEN", "token")
    monkeypatch.setenv("MEMORY_CAPTURE_URL", "https://example.test")
    return lambda text: CliRunner().invoke(app, ["capture", "--stdin"], input=text)


def test_cancel_and_limit(cli, monkeypatch):
    called = []
    monkeypatch.setattr(capture, "preview", lambda *args: called.append(args))
    assert cli("selected").exit_code == 0
    assert cli("a" * 64001).exit_code == 1
    assert len(called) == 1


def test_offline(cli, monkeypatch):
    monkeypatch.setattr(capture, "preview", lambda *args: {"content": "paste", "title": "Title"})

    def offline(*args, **kwargs):
        raise OSError("offline")

    monkeypatch.setattr(capture, "send", offline)
    result = cli("")
    assert result.exit_code == 1 and "unavailable" in result.output
