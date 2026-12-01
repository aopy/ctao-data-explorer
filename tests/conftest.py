import logging
import os
import ssl
import subprocess
import tempfile
import threading
from http.server import HTTPServer
from urllib.parse import urlsplit

import allure
import pytest

from tests.live_config import load_settings
from tests.manifest_download_fixture import manifest_download_fixture  # noqa: F401
from tests.mock_dcache import MockDCacheHandler

PROD_TESTS = {
    "test_login",
    "test_logout",
    "test_download_file",
    "test_download_file_without_login",
}
LIVE_TESTS = PROD_TESTS | {
    "test_query_by_object_name",
    "test_resolve_coordinates_by_ned",
    "test_aladin_external_services",
}


def pytest_addoption(parser):
    parser.addoption(
        "--live",
        action="store_true",
        help="Exercise the live deployment, IAM, storage, resolvers, and sky viewer",
    )


def pytest_configure(config):
    if not config.getoption("--live"):
        return
    for option in ("tracing", "video", "screenshot"):
        if config.getoption(option) != "off":
            raise pytest.UsageError(f"--{option} must be off to protect IAM credentials and tokens")
    if config.option.showlocals:
        raise pytest.UsageError("--showlocals may expose credentials or tokens")
    if not config.option.collectonly:
        try:
            config.live_settings = load_settings()
        except (ValueError, OSError, TypeError) as error:
            raise pytest.UsageError(str(error)) from None


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    if not config.getoption("--live"):
        return
    selected = [
        item
        for item in items
        if item.originalname in LIVE_TESTS
        and (item.get_closest_marker("prod") or item.get_closest_marker("external"))
    ]
    excluded = [item for item in items if item not in selected]
    items[:] = selected
    config.hook.pytest_deselected(items=excluded)
    if {item.originalname for item in items} != LIVE_TESTS:
        raise pytest.UsageError(
            'Run all live scenarios in tests/test_playwright.py with -m "prod or external"'
        )


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item):
    outcome = yield
    report = outcome.get_result()
    if item.config.getoption("--live") and report.skipped:
        report.outcome = "failed"
        report.longrepr = "Required live scenario was skipped"


@pytest.fixture
def resolver_mode(request):
    return getattr(request, "param", "mocked")


@pytest.fixture
def page(page, resolver_mode, pytestconfig):
    """Capture request progress without credentials, query strings, or bodies."""
    if pytestconfig.getoption("--live"):
        # Live IAM and storage requests must not be recorded or intercepted.
        yield page
        return
    events = []
    pending = {}

    def started(request):
        url = urlsplit(request.url)
        label = f"{request.method} {url.scheme}://{url.netloc}{url.path}"
        pending[request] = label
        events.append(f"REQUEST {label}")

    def finished(request):
        pending.pop(request, None)

    page.on("request", started)
    page.on(
        "response",
        lambda response: events.append(
            f"RESPONSE {response.status} {pending.get(response.request, 'completed request')}"
        ),
    )
    page.on("requestfinished", finished)
    page.on(
        "requestfailed",
        lambda request: (
            events.append(f"FAILED {pending.get(request, 'completed request')}"),
            finished(request),
        ),
    )
    if resolver_mode == "mocked":
        page.route("https://aladin.u-strasbg.fr/AladinLite/**", lambda route: route.abort())
        page.route("https://fonts.googleapis.com/**", lambda route: route.abort())
        page.route("https://fonts.gstatic.com/**", lambda route: route.abort())
        page.route(
            "**/api/object_suggest?*",
            lambda route: route.fulfill(json={"results": [], "complete": True}),
        )

        def resolve_object(route):
            data = route.request.post_data_json
            name = (data.get("resolve_name") or data.get("object_name", "")).strip().casefold()
            objects = {
                "crab": ("M 1", 83.633083, 22.0145),
                "mrk 501": ("Mrk 501", 253.467569, 39.760169),
            }
            results = []
            if name in objects:
                canonical_name, ra, dec = objects[name]
                for flag, service in (("use_simbad", "SIMBAD"), ("use_ned", "NED")):
                    if data.get(flag):
                        results.append(
                            {
                                "service": service,
                                "name": canonical_name,
                                "canonical_name": canonical_name,
                                "ra": ra,
                                "dec": dec,
                            }
                        )
            route.fulfill(json={"results": results})

        page.route("**/api/object_resolve", resolve_object)
    yield page
    events.extend(f"PENDING {label}" for label in pending.values())
    diagnostics = "\n".join(events)
    logging.getLogger(__name__).info("Browser requests:\n%s", diagnostics)
    allure.attach(diagnostics, name="Browser requests", attachment_type=allure.attachment_type.TEXT)


@pytest.fixture(scope="session")
def live_settings(pytestconfig):
    return getattr(pytestconfig, "live_settings", None)


@pytest.fixture(scope="function")
def browser_context_args(browser_context_args, pytestconfig):
    return {**browser_context_args, "ignore_https_errors": not pytestconfig.getoption("--live")}


@pytest.fixture(scope="session")
def mock_dcache(pytestconfig):
    """Generate a self-signed cert for localhost so the mock can speak HTTPS."""
    if pytestconfig.getoption("--live"):
        yield None
        return
    cert_dir = tempfile.mkdtemp()
    cert_path = os.path.join(cert_dir, "mock.crt")
    key_path = os.path.join(cert_dir, "mock.key")
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-keyout",
            key_path,
            "-out",
            cert_path,
            "-days",
            "1",
            "-nodes",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=DNS:localhost,IP:127.0.0.1",
        ],
        check=True,
        capture_output=True,
    )

    server = HTTPServer(("0.0.0.0", 9999), MockDCacheHandler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert_path, key_path)
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    server.last_token = None
    server.get_count = 0
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
