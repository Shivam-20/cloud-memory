"""Local product commands. Read checkpoint content from stdin, never arguments."""
import json
import sys
from pathlib import Path
from typing import Optional

import typer

from . import continuity, digest, quality, retrieval
from .access import AccessDenied
from .store import StoreError, NotFound
from .r2 import R2Error


def register(app, store):
    group = typer.Typer(help="Save, compare and complete actor-bound checkpoints.")
    app.add_typer(group, name="handoff")

    def read_input():
        try:
            raw = json.load(sys.stdin)
        except ValueError:
            raise typer.BadParameter("Provide JSON on standard input") from None
        if not isinstance(raw, dict):
            raise typer.BadParameter("Provide a JSON object")
        return raw

    def run(fn, *args, **kwargs):
        try:
            return fn(store(), *args, **kwargs)
        except (ValueError, AccessDenied, StoreError, NotFound, R2Error) as exc:
            raise typer.BadParameter(str(exc)) from exc

    def show(result):
        typer.echo(json.dumps(result, default=str, ensure_ascii=False, indent=2))

    @group.command("save")
    def save(preview: bool = False):
        """Read a JSON checkpoint on stdin. Use --preview to inspect without saving."""
        show(run(continuity.save, read_input(), preview=preview))

    @group.command("resume")
    def resume(checkpoint_id: str, current: bool = False, token_budget: int = 3000):
        """Use --current to read the receiving checkout report from stdin."""
        show(run(continuity.resume, checkpoint_id, current=read_input() if current else None,
                 token_budget=token_budget))

    @group.command("list")
    def sessions(workspace: str):
        show(run(continuity.sessions, workspace))

    @group.command("complete")
    def complete(checkpoint_id: str):
        show(run(continuity.complete, checkpoint_id))

    @app.command("feedback")
    def feedback(retrieval_id: str, memory_id: str, vote: str):
        show(run(retrieval.feedback, retrieval_id, memory_id, vote))

    @app.command("onboard")
    def onboard(workspace: str, token_budget: int = 3000, export: Optional[Path] = None):
        """Preview an onboarding brief or explicitly write a new Markdown file."""
        result = run(continuity.onboard, workspace, token_budget=token_budget)
        if export:
            with export.open("x", encoding="utf-8") as output:
                output.write(result["brief"])
        show(result)

    @app.command("record")
    def record(workspace: str, template: str, save: bool = False):
        """Read template fields on stdin. Preview unless --save is specified."""
        show(run(continuity.record, workspace, template, read_input(), preview=not save))

    @app.command("health")
    def health(workspace: str, queue: Optional[str] = None):
        show(run(quality.health, workspace, queue=queue))

    @app.command("as-of")
    def history(workspace: str, as_of: str, query: str = ""):
        show(run(quality.history, workspace, as_of=as_of, query=query))

    @app.command("digest")
    def report(workspace: str):
        show(run(digest.report, workspace))
