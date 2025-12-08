from unittest.mock import patch

import pytest

from labgrid.binding import BindingState
from labgrid.driver.fastbootdriver import AndroidFastbootDriver
from labgrid.resource.fastboot import AndroidNetFastboot


def _driver():
    driver = AndroidFastbootDriver.__new__(AndroidFastbootDriver)
    driver.state = BindingState.active
    driver.tool = "fastboot"
    driver.sparse_size = None
    driver.fastboot = AndroidNetFastboot(None, name=None, address="192.0.2.1")
    return driver


def test_stage_uploads_and_runs_command():
    driver = _driver()

    with (
        patch("labgrid.driver.fastbootdriver.ManagedFile") as managed,
        patch("labgrid.driver.fastbootdriver.processwrapper.check_wrapped_output") as run,
    ):
        managed.return_value.get_remote_path.return_value = "/remote/payload.bin"
        AndroidFastbootDriver.stage.__wrapped__(driver, "/tmp/payload.bin")

    managed.assert_called_once_with("/tmp/payload.bin", driver.fastboot)
    managed.return_value.sync_to_resource.assert_called_once_with()
    run.assert_called_once_with(
        driver.fastboot,
        ["fastboot", "-s", "udp:192.0.2.1:5554", "stage", "/remote/payload.bin"],
        print_on_silent_log=True,
    )


def test_stage_missing_file():
    driver = _driver()

    with (
        patch("labgrid.driver.fastbootdriver.processwrapper.check_wrapped_output") as run,
        pytest.raises(FileNotFoundError),
    ):
        AndroidFastbootDriver.stage.__wrapped__(driver, "/nonexistent/payload.bin")

    run.assert_not_called()
