"""Command line of the incident investigator."""

from importlib.metadata import version
from typing import Annotated

import typer

app = typer.Typer(no_args_is_help=True)


def print_version(*, requested: bool) -> None:
    if not requested:
        return
    typer.echo(version("incident-investigator"))
    raise typer.Exit


@app.callback()
def investigator(
    *,
    _show_version: Annotated[
        bool,
        typer.Option(
            "--version", callback=print_version, is_eager=True, help="Print the version and exit."
        ),
    ] = False,
) -> None:
    """Find the likely cause of an incident, backed by evidence."""
