from importlib.metadata import version

from typer.testing import CliRunner

from incident_investigator.cli import app


def test_version_option_prints_the_installed_version():
    result = CliRunner().invoke(app, ["--version"])

    assert result.exit_code == 0
    assert result.stdout.strip() == version("incident-investigator")
