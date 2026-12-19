import ast
import re
import time

import pytest
from helper import SystemdRun
from labgrid.driver import ShellDriver


@pytest.fixture
def local_coordinator(shell: ShellDriver):
    """
    Set up the DUT in a way, that it has a labgrid-coordinator running locally and
    the coordinator is used by the labgrid-exporter.
    Afterward make sure the configuration change is undone.
    """
    with SystemdRun(command="labgrid-coordinator -l localhost:20408", shell=shell):
        shell.run_check("echo LABGRID_COORDINATOR_IP=localhost > /etc/labgrid/environment.local")
        shell.run_check("echo LABGRID_COORDINATOR_PORT=20408 >> /etc/labgrid/environment.local")
        shell.run_check("mkdir /etc/systemd/system/labgrid-exporter.service.d/")
        shell.run_check("echo [Service] > /etc/systemd/system/labgrid-exporter.service.d/local.conf")
        shell.run_check(
            "echo EnvironmentFile=/etc/labgrid/environment.local >> "
            "/etc/systemd/system/labgrid-exporter.service.d/local.conf"
        )
        shell.run_check("systemctl daemon-reload")
        shell.run_check("systemctl restart labgrid-exporter")
        yield
        shell.run_check("rm -r /etc/systemd/system/labgrid-exporter.service.d")
        shell.run_check("systemctl daemon-reload")
        shell.run_check("systemctl restart labgrid-exporter")


@pytest.mark.slow
def test_labgrid_resources_simple(shell: ShellDriver, strategy, local_coordinator, check):
    """
    Test for a list of standard resources shat must be exported and available on the coordinator.
    Since they are available we can also test if their parameters are correct.
    """
    exporter = strategy.target_hostname
    expected_resources = (
        (
            f"{exporter}/dut_power/NetworkPowerPort",
            (
                (("params", "host"), f"http://{exporter}/v1/dut/powered/compat"),
                (("params", "index"), "0"),
                (("params", "model"), "rest"),
            ),
        ),
        (
            f"{exporter}/http/RemoteHTTPProvider",
            (
                (("params", "external"), f"http://{exporter}/srv/"),
                (("params", "host"), exporter),
                (("params", "internal"), "/srv/www/"),
            ),
        ),
        (
            f"{exporter}/lxatac-usb-power-p1/NetworkUSBPowerPort",
            (
                (("params", "busnum"), 1),
                (("params", "devnum"), 2),
                (("params", "host"), exporter),
                (("params", "index"), 1),
                (("params", "path"), "1-1"),
                (("params", "model_id"), 9492),
                (("params", "vendor_id"), 1060),
            ),
        ),
        (
            f"{exporter}/lxatac-usb-power-p2/NetworkUSBPowerPort",
            (
                (("params", "busnum"), 1),
                (("params", "devnum"), 2),
                (("params", "host"), exporter),
                (("params", "index"), 2),
                (("params", "path"), "1-1"),
                (("params", "model_id"), 9492),
                (("params", "vendor_id"), 1060),
            ),
        ),
        (
            f"{exporter}/lxatac-usb-power-p3/NetworkUSBPowerPort",
            (
                (("params", "busnum"), 1),
                (("params", "devnum"), 2),
                (("params", "host"), exporter),
                (("params", "index"), 3),
                (("params", "path"), "1-1"),
                (("params", "model_id"), 9492),
                (("params", "vendor_id"), 1060),
            ),
        ),
        (
            f"{exporter}/out_0/HttpDigitalOutput",
            ((("params", "url"), f"http://{exporter}/v1/output/out_0/asserted"),),
        ),
        (
            f"{exporter}/out_1/HttpDigitalOutput",
            ((("params", "url"), f"http://{exporter}/v1/output/out_1/asserted"),),
        ),
        (
            f"{exporter}/serial/NetworkSerialPort",
            (
                (("params", "host"), exporter),
                (("params", "extra", "path"), "/dev/ttySTM1"),
            ),
        ),
        (
            f"{exporter}/tftp/RemoteTFTPProvider",
            (
                (("params", "external"), "/"),
                (("params", "host"), exporter),
                (("params", "internal"), "/srv/tftp/"),
            ),
        ),
    )
    for _ in range(60 // 15):
        resources = set(shell.run_check("LG_COORDINATOR=localhost labgrid-client resources"))
        if resources.issuperset(set(x[0] for x in expected_resources)):
            # We have found all resources in expected_resources (and possibly even more).
            break
        time.sleep(15)
    else:
        pytest.fail("Failed to get resources, even after trying for 1 minute")

    def get_nested(data, path):
        for key in path:
            if isinstance(data, dict):
                data = data[key]
            else:
                return None
        return data

    for expected_resource in expected_resources:
        if not expected_resource[1]:
            # No need to get details from the exporter if no tests are given
            continue

        # get currently running config
        details = shell.run_check(f"LG_COORDINATOR=localhost labgrid-client -vv resources {expected_resource[0]}")
        details = "".join(d for d in details if d.startswith("      "))
        details = ast.literal_eval(details)

        # Perform tests
        for expected_config in expected_resource[1]:
            with check:
                assert get_nested(details, expected_config[0]) == expected_config[1]


@pytest.mark.slow
def test_labgrid_resources_all(shell: ShellDriver, local_coordinator):
    """
    Test if all expected resources are exported to the coordinator.
    Since many of them will be unavailable we can not check for their parameters.
    Thus, we check for presence only.
    """
    expected = {
        ("NetworkPowerPort", "lxatac-00034/dut_power/NetworkPowerPort[/NetworkPowerPort]"),
        ("HTTPProvider", "lxatac-00034/http/RemoteHTTPProvider[/HTTPProvider]"),
        ("AlteraUSBBlaster", "lxatac-00034/lxatac-usb-ports-p1/NetworkAlteraUSBBlaster[/AlteraUSBBlaster]"),
        ("AndroidUSBFastboot", "lxatac-00034/lxatac-usb-ports-p1/RemoteAndroidUSBFastboot[/AndroidUSBFastboot]"),
        ("DFUDevice", "lxatac-00034/lxatac-usb-ports-p1/NetworkDFUDevice[/DFUDevice]"),
        ("IMXUSBLoader", "lxatac-00034/lxatac-usb-ports-p1/NetworkIMXUSBLoader[/IMXUSBLoader]"),
        ("LXAUSBMux", "lxatac-00034/lxatac-usb-ports-p1/NetworkLXAUSBMux[/LXAUSBMux]"),
        ("RKUSBLoader", "lxatac-00034/lxatac-usb-ports-p1/NetworkRKUSBLoader[/RKUSBLoader]"),
        ("USBAudioInput", "lxatac-00034/lxatac-usb-ports-p1/NetworkUSBAudioInput[/USBAudioInput]"),
        ("USBDebugger", "lxatac-00034/lxatac-usb-ports-p1/NetworkUSBDebugger[/USBDebugger]"),
        ("USBMassStorage", "lxatac-00034/lxatac-usb-ports-p1/NetworkUSBMassStorage[/USBMassStorage]"),
        ("USBNetworkInterface", "lxatac-00034/lxatac-usb-ports-p1/RemoteNetworkInterface[/USBNetworkInterface]"),
        ("USBSDMuxDevice", "lxatac-00034/lxatac-usb-ports-p1/NetworkUSBSDMuxDevice[/USBSDMuxDevice]"),
        ("USBSerialPort", "lxatac-00034/lxatac-usb-ports-p1/NetworkSerialPort[/USBSerialPort]"),
        ("USBVideo", "lxatac-00034/lxatac-usb-ports-p1/NetworkUSBVideo[/USBVideo]"),
        ("USBSerialPort", "lxatac-00034/lxatac-usb-ports-p1.1/NetworkSerialPort[/USBSerialPort]"),
        ("USBSerialPort", "lxatac-00034/lxatac-usb-ports-p1.2/NetworkSerialPort[/USBSerialPort]"),
        ("USBSerialPort", "lxatac-00034/lxatac-usb-ports-p1.3/NetworkSerialPort[/USBSerialPort]"),
        ("AlteraUSBBlaster", "lxatac-00034/lxatac-usb-ports-p2/NetworkAlteraUSBBlaster[/AlteraUSBBlaster]"),
        ("AndroidUSBFastboot", "lxatac-00034/lxatac-usb-ports-p2/RemoteAndroidUSBFastboot[/AndroidUSBFastboot]"),
        ("DFUDevice", "lxatac-00034/lxatac-usb-ports-p2/NetworkDFUDevice[/DFUDevice]"),
        ("IMXUSBLoader", "lxatac-00034/lxatac-usb-ports-p2/NetworkIMXUSBLoader[/IMXUSBLoader]"),
        ("LXAUSBMux", "lxatac-00034/lxatac-usb-ports-p2/NetworkLXAUSBMux[/LXAUSBMux]"),
        ("RKUSBLoader", "lxatac-00034/lxatac-usb-ports-p2/NetworkRKUSBLoader[/RKUSBLoader]"),
        ("USBAudioInput", "lxatac-00034/lxatac-usb-ports-p2/NetworkUSBAudioInput[/USBAudioInput]"),
        ("USBDebugger", "lxatac-00034/lxatac-usb-ports-p2/NetworkUSBDebugger[/USBDebugger]"),
        ("USBMassStorage", "lxatac-00034/lxatac-usb-ports-p2/NetworkUSBMassStorage[/USBMassStorage]"),
        ("USBNetworkInterface", "lxatac-00034/lxatac-usb-ports-p2/RemoteNetworkInterface[/USBNetworkInterface]"),
        ("USBSDMuxDevice", "lxatac-00034/lxatac-usb-ports-p2/NetworkUSBSDMuxDevice[/USBSDMuxDevice]"),
        ("USBSerialPort", "lxatac-00034/lxatac-usb-ports-p2/NetworkSerialPort[/USBSerialPort]"),
        ("USBVideo", "lxatac-00034/lxatac-usb-ports-p2/NetworkUSBVideo[/USBVideo]"),
        ("USBSerialPort", "lxatac-00034/lxatac-usb-ports-p2.1/NetworkSerialPort[/USBSerialPort]"),
        ("USBSerialPort", "lxatac-00034/lxatac-usb-ports-p2.2/NetworkSerialPort[/USBSerialPort]"),
        ("USBSerialPort", "lxatac-00034/lxatac-usb-ports-p2.3/NetworkSerialPort[/USBSerialPort]"),
        ("AlteraUSBBlaster", "lxatac-00034/lxatac-usb-ports-p3/NetworkAlteraUSBBlaster[/AlteraUSBBlaster]"),
        ("AndroidUSBFastboot", "lxatac-00034/lxatac-usb-ports-p3/RemoteAndroidUSBFastboot[/AndroidUSBFastboot]"),
        ("DFUDevice", "lxatac-00034/lxatac-usb-ports-p3/NetworkDFUDevice[/DFUDevice]"),
        ("IMXUSBLoader", "lxatac-00034/lxatac-usb-ports-p3/NetworkIMXUSBLoader[/IMXUSBLoader]"),
        ("LXAUSBMux", "lxatac-00034/lxatac-usb-ports-p3/NetworkLXAUSBMux[/LXAUSBMux]"),
        ("RKUSBLoader", "lxatac-00034/lxatac-usb-ports-p3/NetworkRKUSBLoader[/RKUSBLoader]"),
        ("USBAudioInput", "lxatac-00034/lxatac-usb-ports-p3/NetworkUSBAudioInput[/USBAudioInput]"),
        ("USBDebugger", "lxatac-00034/lxatac-usb-ports-p3/NetworkUSBDebugger[/USBDebugger]"),
        ("USBMassStorage", "lxatac-00034/lxatac-usb-ports-p3/NetworkUSBMassStorage[/USBMassStorage]"),
        ("USBNetworkInterface", "lxatac-00034/lxatac-usb-ports-p3/RemoteNetworkInterface[/USBNetworkInterface]"),
        ("USBSDMuxDevice", "lxatac-00034/lxatac-usb-ports-p3/NetworkUSBSDMuxDevice[/USBSDMuxDevice]"),
        ("USBSerialPort", "lxatac-00034/lxatac-usb-ports-p3/NetworkSerialPort[/USBSerialPort]"),
        ("USBVideo", "lxatac-00034/lxatac-usb-ports-p3/NetworkUSBVideo[/USBVideo]"),
        ("USBSerialPort", "lxatac-00034/lxatac-usb-ports-p3.1/NetworkSerialPort[/USBSerialPort]"),
        ("USBSerialPort", "lxatac-00034/lxatac-usb-ports-p3.2/NetworkSerialPort[/USBSerialPort]"),
        ("USBSerialPort", "lxatac-00034/lxatac-usb-ports-p3.3/NetworkSerialPort[/USBSerialPort]"),
        ("USBPowerPort", "lxatac-00034/lxatac-usb-power-p1/NetworkUSBPowerPort[/USBPowerPort]"),
        ("USBPowerPort", "lxatac-00034/lxatac-usb-power-p2/NetworkUSBPowerPort[/USBPowerPort]"),
        ("USBPowerPort", "lxatac-00034/lxatac-usb-power-p3/NetworkUSBPowerPort[/USBPowerPort]"),
        ("HttpDigitalOutput", "lxatac-00034/out_0/HttpDigitalOutput[/HttpDigitalOutput]"),
        ("HttpDigitalOutput", "lxatac-00034/out_1/HttpDigitalOutput[/HttpDigitalOutput]"),
        ("RawSerialPort", "lxatac-00034/serial/NetworkSerialPort[/RawSerialPort]"),
        ("TFTPProvider", "lxatac-00034/tftp/RemoteTFTPProvider[/TFTPProvider]"),
    }

    re_resource = re.compile(r"^\s+Resource '(.+)' \((.+\[\/.+)\):$")

    for _ in range(60 // 15):
        lines = shell.run_check("LG_COORDINATOR=localhost labgrid-client -vv resources | grep Resource")
        exported = set()
        for line in lines:
            if match := re_resource.match(line):
                exported.add((match[1], match[2]))

        if exported == expected:
            break
        time.sleep(15)
    else:
        assert exported == expected


@pytest.mark.slow
def test_labgrid_resources_usb(shell, eet, strategy, local_coordinator):
    """
    Test if a USB device connected to one of the usb-ports is exported correctly.
    """
    if eet:
        eet.link("USB1_IN -> USB1_OUT, USB2_IN -> USB2_OUT, USB3_IN -> USB3_OUT")

    exporter = strategy.target_hostname
    resource_re = re.compile(exporter + r"\/lxatac-usb-ports-p.*\/.*")
    for _ in range(60 // 15):
        resources = shell.run_check("LG_COORDINATOR=localhost labgrid-client resources")
        for resource in resources:
            match = resource_re.match(resource)
            if match:
                break
        else:
            time.sleep(15)
            continue
        break
    else:
        pytest.fail("Failed to get resources, even after trying for 1 minute")


def test_labgrid_coordinator_disabled(shell: ShellDriver):
    """
    The LXA TAC should ship with the labgrid-coordinator service disabled by default.
    Make sure this is the case.
    """

    [state] = shell.run_check("systemctl show -p UnitFileState --value --no-pager labgrid-coordinator.service")
    assert state == "disabled"

    [state] = shell.run_check("systemctl show -p UnitFilePreset --value --no-pager labgrid-coordinator.service")
    assert state == "disabled"


@pytest.mark.slow
def test_labgrid_coordinator_starting(shell: ShellDriver):
    """
    A user should be able to enable the labgrid coordinator, if they wish to.
    So let's make sure it actually starts up if the service is started.
    """

    try:
        shell.run_check("systemctl --no-pager start labgrid-coordinator")

        [state] = shell.run_check("systemctl show -p ActiveState --value --no-pager labgrid-coordinator.service")
        assert state == "active"

        shell.wait_for("ss -tlpn", "20408", timeout=60.0, sleepduration=5)

        [stdout] = shell.run_check("ss -tlpn | grep 20408")
        assert "*:20408" in stdout

        _, _, rc = shell.run("LG_COORDINATOR=localhost labgrid-client resources")
        assert rc == 0

    finally:
        shell.run_check("systemctl --no-pager stop labgrid-coordinator")
