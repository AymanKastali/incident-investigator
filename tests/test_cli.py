from importlib.metadata import version

import pytest
from typer.testing import CliRunner

from incident_investigator.cli import app


def test_version_option_prints_the_installed_version():
    result = CliRunner().invoke(app, ["--version"])

    assert result.exit_code == 0
    assert result.stdout.strip() == version("incident-investigator")


@pytest.mark.parametrize("token", [None, ""])
def test_source_tools_needs_a_token(token):
    environment = {
        "SOURCE_TOOLS_TOKEN": token,
        "LOKI_URL": "http://loki:3100",
        "PROMETHEUS_URL": "http://prometheus:9090",
        "PROVIDER_URL": "http://provider:8000",
    }

    result = CliRunner().invoke(app, ["source-tools"], env=environment)

    assert result.exit_code == 2
    assert "SOURCE_TOOLS_TOKEN" in result.stderr
