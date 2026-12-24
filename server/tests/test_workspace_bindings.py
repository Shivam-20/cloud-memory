import json
import subprocess

import pytest
from typer.testing import CliRunner

from memory_mcp import cli, workspace_bindings as bindings


def git(path, *args):
    subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / "cloud-memory"
    root.mkdir()
    git(root, "init", "-q")
    git(root, "remote", "add", "origin", "https://user:secret@github.com/Shivam-20/cloud-memory.git")
    monkeypatch.chdir(root)
    return root


def test_remote_identity():
    assert bindings.remote_key("git@github.com:Shivam-20/cloud-memory.git") == bindings.remote_key(
        "https://user:pw@github.com/shivam-20/cloud-memory?token=secret")
    assert bindings.remote_key("ssh://git@github.com/Shivam-20/cloud-memory.git") == (
        "github.com/shivam-20/cloud-memory")
    for value in ("file:///tmp/test", "../project", "", "https://example.com"):
        with pytest.raises(bindings.BindingError):
            bindings.remote_key(value)


def test_binding_precedence_and_isolation(repo, monkeypatch):
    bindings.change("cloud-memory")
    data = bindings.binding_file().read_text()
    assert "secret" not in data and str(repo) not in data
    git(repo, "remote", "set-url", "origin", "git@github.com:Shivam-20/cloud-memory.git")
    sub = repo / "server"
    sub.mkdir()
    monkeypatch.chdir(sub)
    assert bindings.resolve() == ("cloud-memory", "repository")
    bindings.change("personal", local=True)
    assert bindings.resolve() == ("personal", "checkout")
    bindings.change("personal", local=True, remove=True)
    git(repo, "remote", "set-url", "origin", "git@github.com:Shivam-20/second-memory.git")
    assert bindings.resolve() is None
    git(repo, "remote", "set-url", "origin", "git@github.com:fork/cloud-memory.git")
    assert bindings.resolve() is None
    git(sub, "init", "-q")
    bindings.change("nested", local=True)
    assert bindings.resolve() == ("nested", "checkout")
    monkeypatch.chdir(repo)
    assert bindings.resolve() is None


def test_ambiguity_and_override(repo, store, monkeypatch):
    db, _ = store
    monkeypatch.setattr(cli, "_store", lambda: db)
    db.store(content="deploy instructions", project="alpha")
    runner = CliRunner()
    assert runner.invoke(cli.app, ["workspace-bind", "alpha"]).exit_code == 0
    preview = runner.invoke(cli.app, ["workspace-resolve"])
    assert json.loads(preview.stdout) == {"workspace": "alpha", "reason": "repository"}
    result = runner.invoke(cli.app, ["context", "deploy"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["selection"] == {"workspace": "alpha", "reason": "repository"}
    bindings.change("beta")
    assert runner.invoke(cli.app, ["context", "deploy"]).exit_code != 0
    explicit = runner.invoke(cli.app, ["context", "deploy", "--workspace", "alpha"])
    assert json.loads(explicit.stdout)["selection"]["reason"] == "explicit workspace"
    assert runner.invoke(cli.app, ["workspace-unbind", "beta"]).exit_code == 0
    db._db.workspaces.insert_one({"slug": "alpha", "status": "archived"})
    assert runner.invoke(cli.app, ["context", "deploy"]).exit_code != 0


def test_no_git_and_corrupt_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", "")
    assert bindings.resolve() is None
    with pytest.raises(bindings.BindingError):
        bindings.change("alpha")
    bindings.change("alpha", local=True)
    assert bindings.resolve() == ("alpha", "checkout")
    bindings.binding_file().write_text("{")
    with pytest.raises(bindings.BindingError):
        bindings.resolve()


def test_worktree_and_alias(repo, tmp_path, monkeypatch):
    bindings.change("cloud-memory", remote="git@github-shivam20:Shivam-20/cloud-memory.git")
    git(repo, "remote", "set-url", "origin", "git@github-shivam20:Shivam-20/cloud-memory.git")
    # A second checkout uses the same origin, independent of its directory or HEAD.
    second = tmp_path / "renamed"
    second.mkdir()
    git(second, "init", "-q")
    git(second, "remote", "add", "origin", "git@github-shivam20:Shivam-20/cloud-memory.git")
    monkeypatch.chdir(second)
    assert bindings.resolve() == ("cloud-memory", "repository")


def test_detached_linked_checkout(repo, tmp_path, monkeypatch):
    bindings.change("cloud-memory")
    bindings.change("main-only", local=True)
    # Minimal worktree metadata, with a detached HEAD and shared origin config.
    checkout = tmp_path / "linked"
    checkout.mkdir()
    worktree = repo / ".git" / "worktrees" / "linked"
    worktree.mkdir(parents=True)
    (checkout / ".git").write_text(f"gitdir: {worktree}\n")
    (worktree / "commondir").write_text("../..\n")
    (worktree / "HEAD").write_text("a" * 40 + "\n")
    (worktree / "gitdir").write_text(str(checkout / ".git") + "\n")
    monkeypatch.chdir(checkout)
    assert bindings.resolve() == ("cloud-memory", "repository")
    bindings.change("branch-specific", local=True)
    assert bindings.resolve() == ("branch-specific", "checkout")
    monkeypatch.chdir(repo)
    assert bindings.resolve() == ("main-only", "checkout")


def test_local_mcp_selection(repo, store, monkeypatch):
    import asyncio
    from memory_mcp import server
    monkeypatch.setattr(server, "_store_obj", lambda: store[0])
    bindings.change("cloud-memory")
    store[0].store(content="deploy now", project="cloud-memory")
    result = asyncio.run(server.create_server().call_tool("memory_context", {"task": "deploy"}))
    payload = json.loads(result.content[0].text)
    assert payload["selection"] == {"workspace": "cloud-memory", "reason": "repository"}
    assert "deploy now" in payload["brief"]
    assert str(repo) not in result.content[0].text
