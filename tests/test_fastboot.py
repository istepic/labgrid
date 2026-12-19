from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from labgrid.binding import BindingState
from labgrid.driver.fastbootdriver import AndroidFastbootDriver
from labgrid.resource.udev import AndroidUSBFastboot


@pytest.fixture
def driver():
    driver = AndroidFastbootDriver.__new__(AndroidFastbootDriver)
    driver.state = BindingState.active
    driver.tool = "fastboot"
    driver.sparse_size = None
    driver.fastboot = Mock(spec=AndroidUSBFastboot, path="1-2.3")
    return driver


@pytest.fixture
def run():
    with patch("labgrid.driver.fastbootdriver.processwrapper.check_wrapped_output") as run:
        yield run


@pytest.fixture
def managed():
    with patch("labgrid.driver.fastbootdriver.ManagedFile") as managed:
        managed.return_value.get_remote_path.return_value = "/cache/boot.img"
        yield managed


@pytest.mark.parametrize("filename", ["/local/boot.img", Path("/local/boot.img")])
def test_flash_local_file_is_synced(driver, run, managed, filename):
    AndroidFastbootDriver.flash.__wrapped__(driver, "boot", filename)

    managed.assert_called_once_with(filename, driver.fastboot)
    managed.return_value.sync_to_resource.assert_called_once_with()
    run.assert_called_once_with(
        driver.fastboot,
        ["fastboot", "-s", "usb:1-2.3", "flash", "boot", "/cache/boot.img"],
        print_on_silent_log=True,
    )


@pytest.mark.parametrize("filename", [":/srv/images/boot.img", Path(":/srv/images/boot.img")])
def test_flash_remote_file_is_not_uploaded(driver, run, managed, filename):
    AndroidFastbootDriver.flash.__wrapped__(driver, "boot", filename)

    managed.assert_not_called()
    run.assert_called_once_with(
        driver.fastboot,
        ["fastboot", "-s", "usb:1-2.3", "flash", "boot", "/srv/images/boot.img"],
        print_on_silent_log=True,
    )


def test_boot_local_file_is_synced(driver, run, managed):
    AndroidFastbootDriver.boot.__wrapped__(driver, "/local/boot.img")

    managed.assert_called_once_with("/local/boot.img", driver.fastboot)
    managed.return_value.sync_to_resource.assert_called_once_with()
    run.assert_called_once_with(
        driver.fastboot,
        ["fastboot", "-s", "usb:1-2.3", "boot", "/cache/boot.img"],
        print_on_silent_log=True,
    )


def test_boot_remote_file_is_not_uploaded(driver, run, managed):
    AndroidFastbootDriver.boot.__wrapped__(driver, ":/srv/images/boot.img")

    managed.assert_not_called()
    run.assert_called_once_with(
        driver.fastboot,
        ["fastboot", "-s", "usb:1-2.3", "boot", "/srv/images/boot.img"],
        print_on_silent_log=True,
    )
