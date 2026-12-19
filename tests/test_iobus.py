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
    assert "*:8080" in stdout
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


@pytest.mark.slow
@pytest.mark.lg_feature("eet")
def test_iobus_virtual_node(shell: ShellDriver, strategy, target):
    exporter = strategy.target_hostname

    try:
        # Bring up CAN1: can0_iobus and can1 are linked via the EET, thus we now have two CAN-nodes on the bus.
        # This means the bus is working, and we can attach our virtual node to either interface later on.
        shell.run_check("ip link set can1 type can bitrate 100000")
        shell.run_check("ip link set can1 up")

        # Configure the labgrid-exporter to provide the virtual LXA IOBus node
        shell.run_check(
            'echo {% set lxa_iobus_4do3di3ai.node_ids = [\\"4DO-3DI-3AI-00005.01337\\"] %} >> '
            "/etc/labgrid/userconfig.yaml"
        )
        shell.run_check("systemctl restart labgrid-exporter.service")

        # Preflight-Check: The bus should be idle
        server_state = requests.get(f"http://{strategy.network.address}:8080/server-info/")
        assert server_state.status_code == 200
        server_state = server_state.json()
        assert server_state["can_tx_error"] is False

        def get_nodes():
            nodes = requests.get(f"http://{strategy.network.address}:8080/nodes/")
            assert nodes.status_code == 200
            nodes = nodes.json()
            return nodes["result"]

        assert len(get_nodes()) == 0  # Make sure we are starting with no other node attached

        # HACK: Stage the file on HTTP and download it on the TAC to work around shell.put() issues
        # TODO: Rework once we have SSH to the DUT
        target.activate(strategy.httpprovider)
        # HACK: Use a filename that does not end in *.py to work around issues with the lab-www-server.
        url = strategy.httpprovider.stage("dut_scripts/iobus-sim-node.py.txt")
        shell.run_check(f"curl --silent --show-error --fail --output /tmp/iobus-sim-node.py {url}")
        with SystemdRun("python3 /tmp/iobus-sim-node.py -l INFO --serial 1337 can1", shell=shell):
            # Check if the node appears
            # Scanning the bus for the node can take some time. But it's cheap, so let's poll often.
            for _ in range(60 // 5):
                nodes = get_nodes()
                if len(nodes):
                    break
                time.sleep(5)
            else:
                pytest.fail("Simulated note did not appear in time")
            assert nodes == ["4DO-3DI-3AI-00005.01337"]

            # Check if the resources appear in labgrid:
            # Polling labgrid is expensive, so let's do it less often.
            expected_resources = {
                f"{exporter}/4DO-3DI-3AI-00005.01337-IN0/NetworkLXAIOBusPIO",
                f"{exporter}/4DO-3DI-3AI-00005.01337-IN1/NetworkLXAIOBusPIO",
                f"{exporter}/4DO-3DI-3AI-00005.01337-IN2/NetworkLXAIOBusPIO",
                f"{exporter}/4DO-3DI-3AI-00005.01337-OUT0/NetworkLXAIOBusPIO",
                f"{exporter}/4DO-3DI-3AI-00005.01337-OUT1/NetworkLXAIOBusPIO",
                f"{exporter}/4DO-3DI-3AI-00005.01337-OUT2/NetworkLXAIOBusPIO",
                f"{exporter}/4DO-3DI-3AI-00005.01337-OUT3/NetworkLXAIOBusPIO",
            }
            for _ in range(60 // 15):
                resources, _, _ = shell.run(f"labgrid-client r | grep {exporter}/4DO-3DI-3AI-00005.01337")
                if set(resources) == expected_resources:
                    break
                time.sleep(15)
            assert set(resources) == expected_resources

        # Check if the virtual node appears in the IOBus server's cache:
        [cache] = shell.run_check("cat /var/cache/lxa-iobus/lss-cache")
        cache = json.loads(cache)
        assert [1287, 2, 3, 1337] in cache

    finally:
        # Do not check for errors here: A failing step must not prevent the remaining cleanup.
        shell.run("ip link set can1 down")
        shell.run("cp /etc/labgrid/userconfig.yaml.default /etc/labgrid/userconfig.yaml")
        shell.run_check("systemctl restart labgrid-exporter.service")
