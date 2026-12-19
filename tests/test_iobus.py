import json
import time

import pytest
import requests
from helper import SystemdRun
from labgrid.driver import ShellDriver


def test_iobus_running(shell):
    """
    Test if the LXA IOBus server is running.
    """
    [state] = shell.run_check("systemctl show -p ActiveState --value --no-pager lxa-iobus.service")
    assert state == "active"

    stdout = shell.run_check("ss -tlpn | grep 8080")
    stdout = "\n".join(stdout)
    assert "[::]:8080" in stdout
    assert "0.0.0.0:8080" in stdout


def test_iobus_website(shell, strategy):
    """
    Test if the LXA IOBus server serves it's website.
    """
    r = requests.get(f"http://{strategy.network.address}:8080")
    assert r.status_code == 200
    assert "<title>LXA IOBus Server</title>" in r.text


def test_iobus_server_state(shell, strategy, check):
    """
    Test if the LXA IOBus server reports a useful state.

    In the test fixture there is no LXA IOBus node connected to the LXA TAC.
    Thus can_tx_state will be "error" - but everything else should look normal.
    """
    r = requests.get(f"http://{strategy.network.address}:8080/server-info/")
    assert r.status_code == 200

    state = json.loads(r.text)

    [hostname] = shell.run_check("hostname")

    with check:
        assert "hostname" in state and state["hostname"] == hostname

    with check:
        assert "can_interface" in state and state["can_interface"] == "can0_iobus"

    with check:
        assert "can_interface_is_up" in state and state["can_interface_is_up"]

    with check:
        assert "lss_state" in state and state["lss_state"] == "Idle"

    with check:
        assert "can_tx_error" in state and isinstance(state["can_tx_error"], bool)


def test_iobus_server_api(shell, strategy, check):
    """
    Test if the LXA IOBus server reports a useful node list.

    Since the testbed does not have an IOBus node connected we can only check, if the server actually reports an
    empty node list.
    """
    r = requests.get(f"http://{strategy.network.address}:8080/nodes/")
    assert r.status_code == 200

    r = json.loads(r.text)

    with check:
        assert "code" in r and r["code"] == 0

    with check:
        assert "error_message" in r and r["error_message"] == ""

    with check:
        assert "result" in r and isinstance(r["result"], list) and not r["result"]


def test_iobus_service_hardening(shell, check):
    """
    Test if the hardening options for the LXA IOBus server have been applied.

    @relation(CYSEC-8, scope=function)
    """

    def _assert_value(property_name: str, should: str) -> None:
        value = shell.run_check(f"systemctl show -p {property_name} --value --no-pager lxa-iobus.service")
        with check:
            assert len(value) == 1  # len(value) == 0 would be an empty result.
            assert value[0] == should

    _assert_value("PrivateDevices", "yes")
    _assert_value("PrivateTmp", "yes")
    _assert_value("ProtectControlGroups", "yes")
    _assert_value("ProtectKernelModules", "yes")
    _assert_value("ProtectKernelTunables", "yes")
    _assert_value("ProtectKernelLogs", "yes")
    _assert_value("ProtectSystem", "strict")
    _assert_value("ReadWritePaths", "/var/cache/lxa-iobus")
