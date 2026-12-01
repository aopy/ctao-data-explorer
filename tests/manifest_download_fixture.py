"""Real frozen-download endpoints and HTTPS redirects with deterministic IAM/TAP doubles."""

import hashlib
import json
import ssl
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from download_service import download_snapshots
from download_service.config import DownloadSettings, get_download_settings
from download_service.download_store import get_download_store
from download_service.main import create_app
from download_service.tests.test_download_snapshots import MemoryStore
from fastapi.testclient import TestClient


@pytest.fixture
def manifest_download_fixture(tmp_path, monkeypatch):
    cert, key = tmp_path / "ca.pem", tmp_path / "key.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=DNS:localhost",
            "-addext",
            "basicConstraints=critical,CA:TRUE",
            "-keyout",
            str(key),
            "-out",
            str(cert),
        ],
        check=True,
        capture_output=True,
    )
    contents = {
        f"dl3-fixture-{i}.fits": b"SIMPLE = T\n" + bytes([i, 0, 255]) * 4096 for i in range(2)
    }
    requests = []
    client_holder = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            if self.path.startswith("/v1/downloads/"):
                if self.headers.get("Authorization") != "Bearer fixture-user":
                    self.send_error(401)
                    return
                response = client_holder[0].get(self.path, follow_redirects=False)
                self.send_response(response.status_code)
                for name in ("location", "cache-control", "retry-after"):
                    if name in response.headers:
                        self.send_header(name, response.headers[name])
                self.end_headers()
                return
            name, _, query = self.path.removeprefix("/data/").partition("?")
            authorized = query == "authz=fixture-storage" and "Authorization" not in self.headers
            requests.append((name, authorized))
            if not authorized or name not in contents:
                self.send_error(403)
                return
            data = contents[name]
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    server.socket = tls.wrap_socket(server.socket, server_side=True)
    base = f"https://localhost:{server.server_port}"
    settings = DownloadSettings(
        _env_file=None,
        IAM_TOKEN_ENDPOINT="https://iam.invalid/token",
        DOWNLOAD_SERVICE_CLIENT_ID="fixture",
        DOWNLOAD_SERVICE_CLIENT_SECRET="fixture",
        DOWNLOAD_PUBLIC_ORIGIN=base,
        DOWNLOAD_COLLECTIONS_JSON=json.dumps(
            {
                "open": {
                    "lfn_prefix": "lfn:/fixture/",
                    "storage_prefix": base + "/data/",
                    "scope": "storage.read:/data/",
                    "public": True,
                }
            }
        ),
    )

    async def catalogue(*_args):
        return [
            {
                "obs_id": str(i),
                "lfn": "lfn:/fixture/" + name,
                "size_bytes": len(data),
                "checksum": {"algorithm": "sha256", "value": hashlib.sha256(data).hexdigest()},
            }
            for i, (name, data) in enumerate(contents.items())
        ]

    async def exchange(*_args):
        return "fixture-storage", 300

    monkeypatch.setattr(download_snapshots, "catalogue", catalogue)
    monkeypatch.setattr(download_snapshots, "collection_token", exchange)
    app = create_app()
    store = MemoryStore()
    app.dependency_overrides[get_download_settings] = lambda: settings
    app.dependency_overrides[get_download_store] = lambda: store
    app.dependency_overrides[download_snapshots.identity] = lambda: (
        {"iss": "https://iam.invalid/", "sub": "alice"},
        "fixture-user",
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    with TestClient(app) as client:
        client_holder.append(client)
        thread.start()

        def create(route):
            payload = route.request.post_data_json
            assert set(payload) == {"basket_id"}
            response = client.post("/v1/downloads", json=payload)
            route.fulfill(
                status=response.status_code, content_type="application/json", body=response.text
            )

        def manifest(route):
            from urllib.parse import urlsplit

            path = urlsplit(route.request.url).path.replace("/auth/downloads/", "/v1/downloads/")
            response = client.get(path)
            route.fulfill(
                status=response.status_code, content_type="application/x-ndjson", body=response.text
            )

        try:
            yield SimpleNamespace(
                create=create,
                manifest=manifest,
                client=client,
                base=base,
                cert=cert,
                contents=contents,
                requests=requests,
            )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
