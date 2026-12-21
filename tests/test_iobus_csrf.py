import subprocess

import pytest
import requests

# Use a node-id that is guaranteed to be non-existing to prevent accidental state changes.
# This is fine, as we can still differentiale an unknown node from a CSRF protection hit.
CSRF_NODE = "csrf-test"

# One path for every kind of content served by the IOBus server
CSRF_READ_PATHS = (
    "",  # web interface
    "node",
    "isp",
    "static/common.js",  # static files
    "server-info/",  # REST API
    "nodes/",
    "api/v2/status",
)

# All endpoints that change a state: path, body, expected status code and expected content for an unknown node
CSRF_WRITE_ENDPOINTS = (
    (f"nodes/{CSRF_NODE}/toggle-locator/", None, 200, "unknown node name"),
    (f"nodes/{CSRF_NODE}/pins/OUT0/", {"value": "1"}, 200, "unknown node name"),
    (f"nodes/{CSRF_NODE}/update/", None, 200, "unknown node name"),
    (f"api/v2/node/{CSRF_NODE}/raw_sdo/0x2000/1", b"\x00", 404, "Node ID not found"),
)


def test_iobus_csrf_same_origin_read(strategy, shell, check):
    """
    Make sure a browser can access the web interface, the API and static files.

    Browsers do not send an Origin when the user navigates to a page, but may do so for requests made by a page.
    """
    base_url = f"http://{strategy.network.address}:8080"

    for path in CSRF_READ_PATHS:
        r = requests.get(f"{base_url}/{path}", timeout=10)
        with check:
            assert r.status_code == 200, f"/{path} is not accessible without an Origin"

        r = requests.get(f"{base_url}/{path}", headers={"Origin": base_url}, timeout=10)
        with check:
            assert r.status_code == 200, f"/{path} is not accessible with a matching Origin"


@pytest.mark.parametrize("scheme", ("http", "https"))
def test_iobus_csrf_same_origin_write(strategy, shell, check, scheme):
    """
    Make sure a page served by the IOBus server can write to the API.

    The scheme of the Origin is ignored by the server, so that it can be used behind a TLS-terminating reverse proxy.
    """
    host = f"{strategy.network.address}:8080"

    for path, data, status_code, content in CSRF_WRITE_ENDPOINTS:
        r = requests.post(f"http://{host}/{path}", data=data, headers={"Origin": f"{scheme}://{host}"}, timeout=10)
        with check:
            assert r.status_code == status_code, f"Unexpected status for /{path}"
        with check:
            assert content in r.text, f"Request to /{path} did not reach the API"


def test_iobus_csrf_cross_origin_read(strategy, shell, check):
    """
    Make sure read-only requests are not affected by the CSRF protection.

    The server only rejects requests that may change a state.
    """
    for path in CSRF_READ_PATHS:
        r = requests.get(
            f"http://{strategy.network.address}:8080/{path}",
            headers={"Origin": "http://csrf.example.com"},
            timeout=10,
        )
        with check:
            assert r.status_code == 200, f"/{path} is not accessible"


@pytest.mark.parametrize(
    "origin",
    (
        "http://csrf.example.com",  # some other website
        "http://csrf.example.com:8080",  # some other website using the same port
        "http://{address}",  # another web server on the same host, e.g. the tacd
        "http://{address}:8081",
        "null",  # e.g. a sandboxed iframe
    ),
)
def test_iobus_csrf_cross_origin_write(strategy, shell, check, origin):
    """Make sure other websites can not write to the API using the browser of a user."""
    for path, data, _, content in CSRF_WRITE_ENDPOINTS:
        r = requests.post(
            f"http://{strategy.network.address}:8080/{path}",
            data=data,
            headers={"Origin": origin.format(address=strategy.network.address)},
            timeout=10,
        )
        with check:
            assert r.status_code == 403, f"Cross-origin write to /{path} was not rejected"
        with check:
            assert content not in r.text, f"Cross-origin write to /{path} reached the API"


@pytest.mark.parametrize(
    "command",
    (
        ("curl", "--silent", "--show-error", "--fail"),
        ("wget", "--quiet", "--output-document=-"),
    ),
    ids=("curl", "wget"),
)
def test_iobus_csrf_cli_read(strategy, shell, command):
    """Make sure command line tools on the test host can read from the API."""
    url = f"http://{strategy.network.address}:8080/server-info/"
    r = subprocess.run([*command, url], check=True, stdout=subprocess.PIPE, text=True, timeout=30)
    assert "can_interface" in r.stdout


@pytest.mark.parametrize(
    "command",
    (
        ("curl", "--silent", "--show-error", "--fail", "--data", "value=1"),
        ("wget", "--quiet", "--output-document=-", "--post-data", "value=1"),
    ),
    ids=("curl", "wget"),
)
def test_iobus_csrf_cli_write(strategy, shell, command):
    """Make sure command line tools on the test host can write to the API."""
    url = f"http://{strategy.network.address}:8080/nodes/{CSRF_NODE}/pins/OUT0/"
    r = subprocess.run([*command, url], check=True, stdout=subprocess.PIPE, text=True, timeout=30)
    assert "unknown node name" in r.stdout
