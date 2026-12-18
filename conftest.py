import os
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from time import monotonic
from typing import TYPE_CHECKING

import pytest
from labgrid.driver import BareboxDriver, ShellDriver

if TYPE_CHECKING:
    import lxatac_eet

if os.environ.get("CI"):
    pytest_plugins = ["postmortem"]


@pytest.fixture(scope="function")
def barebox(strategy) -> BareboxDriver:
    strategy.transition("barebox")
    return strategy.barebox


@pytest.fixture(scope="function")
def shell(strategy) -> ShellDriver:
    strategy.transition("shell")
    return strategy.shell


@pytest.fixture(scope="session")
def rauc_bundle(target, strategy, env) -> str:
    """Stages the RAUC-bundle and returns the URL to the staged bundle."""
    bundle = env.config.get_image_path("rauc_bundle")
    target.activate(strategy.httpprovider)
    return strategy.httpprovider.stage(bundle)


@pytest.fixture
def eet(strategy) -> Iterator["lxatac_eet.LxatacEETDriver | None"]:
    eet = strategy.eet
    yield eet
    if eet:
        eet.link("")


@pytest.fixture(scope="function")
def log_duration(record_property) -> Callable[[str], AbstractContextManager[None]]:
    """
    Allows to log the duration of a context as a property of the executed test.
    This can be used to measure the duration of specific commands and write the result to the junitXML.
    Use this fixture as a context manager:
    > with log_duration("property-name"):
    >     time.sleep(1)
    """

    @contextmanager
    def duration_logger(name: str) -> Iterator[None]:
        start = monotonic()
        yield
        record_property(name, monotonic() - start)

    return duration_logger


def pytest_configure(config):
    config.addinivalue_line("markers", "slow: These tests run especially slow.")
