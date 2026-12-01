"""Render the real pinned chart without contacting a cluster."""

import json
import subprocess
import tarfile
from pathlib import Path

import allure
import pytest

ROOT = Path(__file__).resolve().parents[2]
HELM = ROOT / ".toolkit/bin/helm"
YQ = ROOT / ".toolkit/bin/yq"
ENABLED = [
    "--set",
    "bff.enabled=true",
    "--set",
    "bff.secrets.existingSecret=test-bff",
    "--set",
    "bff.config.iamIssuerUri=https://iam.example.org",
    "--set",
    "bff.config.allowedOrigins=https://explorer.example.org",
    "--set",
    "bff.config.postLogoutRedirectUri=https://explorer.example.org",
]


def render(*args):
    result = subprocess.run(
        [
            str(HELM),
            "template",
            "test",
            str(ROOT / "chart"),
            *args,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    parsed = subprocess.run(
        [str(YQ), "eval-all", "-o=json", "-I=0", "[.]", "-"],
        input=result.stdout,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(parsed.stdout)


def resource(resources, kind, suffix):
    return next(
        r for r in resources if r["kind"] == kind and r["metadata"]["name"].endswith(suffix)
    )


def test_disabled_preserves_legacy_auth():
    with allure.step("Default render retains legacy auth and creates no BFF resources"):
        resources = render()
        resource(resources, "Deployment", "-auth")
        assert not any("bff" in r["metadata"]["name"] for r in resources)


def test_package_preserves_helm_test_hooks(tmp_path):
    with allure.step("Package the chart and retain Helm hooks while excluding regression tests"):
        subprocess.run(
            [str(HELM), "package", str(ROOT / "chart"), "--destination", str(tmp_path)],
            capture_output=True,
            text=True,
            check=True,
        )
        package = next(tmp_path.glob("*.tgz"))
        with tarfile.open(package) as archive:
            names = archive.getnames()
        assert "ctao-data-explorer/templates/tests/test_python.yaml" in names
        assert "ctao-data-explorer/templates/tests/test_k6.yaml" in names
        assert not any(name.startswith("ctao-data-explorer/tests/") for name in names)

    with allure.step("Render the packaged Playwright hook with AIV testing enabled"):
        result = subprocess.run(
            [
                str(HELM),
                "template",
                "test",
                str(package),
                "-f",
                str(ROOT / "chart/values-aiv.yaml"),
                "--set",
                "iam.enabled=false",
                "--set",
                "gcert-issuer.enabled=false",
                "--show-only",
                "templates/tests/test_python.yaml",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        assert '"helm.sh/hook": test' in result.stdout
        assert "python -m pytest /repo/tests/test_playwright.py" in result.stdout
        assert "tar -czf allure.tar.gz" in result.stdout


def routes(resources):
    config = resource(resources, "ConfigMap", "explorer-bff-routes")
    return yaml_load(config["data"]["application.yml"])["spring"]["cloud"]["gateway"]["server"][
        "webmvc"
    ]["routes"]


def yaml_load(text):
    parsed = subprocess.run(
        [str(YQ), "-o=json", "-I=0", "."], input=text, capture_output=True, text=True, check=True
    )
    return json.loads(parsed.stdout)


def test_routes_require_login():
    with allure.step("Every relayed route needs a login and relays the session token"):
        resources = render(
            *ENABLED,
            "--set",
            "download.enabled=true",
            "--set",
            "download.secrets.existingSecret=download",
        )
        by_id = {r["id"]: r for r in routes(resources)}
        assert set(by_id) == {
            "explorer-dataaccess",
            "explorer-download-snapshots",
            "explorer-download",
        }
        for route in by_id.values():
            assert {"RequireLogin=", "TokenRelay="} <= set(route["filters"])
        assert "ApiRateLimit=" in by_id["explorer-dataaccess"]["filters"]
        assert not any("ApiRateLimit=" in r["filters"] for i, r in by_id.items() if "download" in i)
        assert "PrefixPath=/api" in by_id["explorer-dataaccess"]["filters"]
        assert "PrefixPath=/api/v1" in by_id["explorer-download"]["filters"]
        assert by_id["explorer-download-snapshots"]["predicates"] == ["Path=/v1/downloads/**"]
        config = resource(resources, "ConfigMap", "explorer-bff-routes")["data"]["application.yml"]
        assert "public-paths" not in config


def test_internal_deployment():
    with allure.step("BFF mounts routes, stays internal and uses the bundled Redis"):
        resources = render(*ENABLED)
        assert [r["id"] for r in routes(resources)] == ["explorer-dataaccess"]
        pod = resource(resources, "Deployment", "-bff")["spec"]["template"]["spec"]
        assert pod["securityContext"]["seccompProfile"]["type"] == "RuntimeDefault"
        container = pod["containers"][0]
        assert container["image"] == "harbor.cta-observatory.org/aai/web-bff:v1.0.0-rc.1"
        assert container["securityContext"]["allowPrivilegeEscalation"] is False
        assert {"name": "routes", "mountPath": "/app/config", "readOnly": True} in container[
            "volumeMounts"
        ]
        assert any(
            v.get("configMap", {}).get("name") == "explorer-bff-routes" for v in pod["volumes"]
        )
        env = resource(resources, "ConfigMap", "-bff")["data"]
        assert env["REDIS_HOST"] == "explorer-bff-redis"
        assert env["REDIS_SSL"] == "false"
        ingress = resource(resources, "Ingress", "ctao-data-explorer")
        assert all(
            "web-bff" not in p["backend"]["service"]["name"]
            for r in ingress["spec"]["rules"]
            for p in r["http"]["paths"]
        )


def test_redis_is_dedicated_and_isolated():
    with allure.step("Session Redis uses credentials and accepts only BFF traffic"):
        resources = render(*ENABLED)
        redis = resource(resources, "Deployment", "-bff-redis")
        container = redis["spec"]["template"]["spec"]["containers"][0]
        assert "--requirepass" in container["args"][0]
        secret = container["env"][0]["valueFrom"]["secretKeyRef"]
        assert secret == {"name": "test-bff", "key": "REDIS_PASSWORD"}
        policy = resource(resources, "NetworkPolicy", "-bff-redis")["spec"]
        assert policy["egress"] == []
        bff = resource(resources, "Deployment", "-bff")
        assert policy["ingress"][0]["from"][0]["podSelector"] == bff["spec"]["selector"]
        assert resource(resources, "Service", "explorer-bff-redis")


def test_bff_network_policy_is_upstream_and_scoped():
    with allure.step("Upstream NetworkPolicy reaches Redis and both application services"):
        resources = render(*ENABLED)
        spec = resource(resources, "NetworkPolicy", "-bff")["spec"]
        ports = {p["port"] for rule in spec["egress"] for p in rule["ports"]}
        assert {6379, 443, 8000, 8002} <= ports
        redis_rule = next(r for r in spec["egress"] if r["ports"][0]["port"] == 6379)
        assert redis_rule["to"][0]["podSelector"]["matchLabels"] == {
            "explorer.ctao.org/component": "bff-redis"
        }


def test_external_tls_redis_replaces_bundled():
    with allure.step("External Redis uses TLS and removes the bundled Redis"):
        resources = render(
            *ENABLED,
            "--set",
            "bffIntegration.bundledRedis=false",
            "--set",
            "bff.config.redisHost=redis.example.org",
            "--set-string",
            "bff.config.redisSsl=true",
        )
        assert not any(r["metadata"]["name"].endswith("-bff-redis") for r in resources)
        env = resource(resources, "ConfigMap", "-bff")["data"]
        assert env["REDIS_HOST"] == "redis.example.org"
        assert env["REDIS_SSL"] == "true"


def test_private_ca_trust_store_via_values():
    with allure.step("Trust store is wired with documented upstream values"):
        pod = resource(
            render(
                *ENABLED,
                "--set-json",
                'bff.extraEnv=[{"name":"JAVA_TOOL_OPTIONS","value":"-Djavax.net.ssl.trustStore=/etc/ca/truststore.p12"}]',
            ),
            "Deployment",
            "-bff",
        )["spec"]["template"]["spec"]
        env = {e["name"]: e["value"] for e in pod["containers"][0]["env"]}
        assert "trustStore=/etc/ca/truststore.p12" in env["JAVA_TOOL_OPTIONS"]


@pytest.mark.parametrize(
    "override",
    [
        "bff.ingress.enabled=true",
        "bff.redis.enabled=true",
        "bff.autoscaling.enabled=true",
        "bff.secrets.existingSecret=",
        "bffIntegration.routesConfigMap=other-routes",
        "bffIntegration.bundledRedis=false",
        "nameOverride=other",
    ],
)
def test_invalid_settings_fail(override):
    with allure.step("Reject unsafe or incomplete BFF configuration"):
        with pytest.raises(subprocess.CalledProcessError):
            render(*ENABLED, "--set", override)


def test_external_redis_without_tls_fails():
    with allure.step("External Redis must use TLS"):
        with pytest.raises(subprocess.CalledProcessError):
            render(
                *ENABLED,
                "--set",
                "bffIntegration.bundledRedis=false",
                "--set",
                "bff.config.redisHost=redis.example.org",
            )


def test_upstream_egress_ports_match_pod_ports():
    with allure.step("NetworkPolicy ports follow the backend and download target ports"):
        values = yaml_load((ROOT / "chart/values.yaml").read_text())
        egress = values["bff"]["networkPolicy"]["upstreamEgress"]
        assert egress["backend"]["port"] == values["backend"]["service"]["targetPort"]
        assert egress["download"]["port"] == values["download"]["service"]["targetPort"]
