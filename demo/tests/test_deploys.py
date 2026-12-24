from datetime import UTC, datetime, timedelta

import pytest

from payment_demo.deploys import DeployedService, record_deploy


def test_records_a_deploy_with_the_current_time(database):
    record_deploy(database, DeployedService.PAYMENTS, "1.4.2")

    rows = database.execute("SELECT service, version, deployed_at FROM deploys").fetchall()
    assert len(rows) == 1
    service, version, deployed_at = rows[0]
    assert (service, version) == ("payments", "1.4.2")
    assert abs(datetime.now(UTC) - deployed_at) < timedelta(seconds=5)


@pytest.mark.parametrize("version", ["", " "])
def test_refuses_a_blank_version(database, version):
    with pytest.raises(ValueError, match="version"):
        record_deploy(database, DeployedService.PAYMENTS, version)

    assert database.execute("SELECT * FROM deploys").fetchall() == []
