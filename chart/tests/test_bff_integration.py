"""Render the real pinned chart without contacting a cluster."""

import importlib.util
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
    "bffIntegration.redisSecret=test-redis",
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
            "--post-renderer",
            str(ROOT / "chart/bff-post-renderer.py"),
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


def test_internal_deployment_and_routes():
    with allure.step("Render BFF with both protected application routes"):
        resources = render(
            *ENABLED,
            "--set",
            "download.enabled=true",
            "--set",
            "download.secrets.existingSecret=download",
        )
        config = resource(resources, "ConfigMap", "-bff-integration")
        routes = config["data"]["application.yaml"]
        assert "Path=/v1/dataaccess/**" in routes
        assert "PrefixPath=/api/v1" in routes
        assert "Path=/v1/download/**" in routes
        assert "/v1/dataaccess/**" not in routes.split("public-paths:")[1]
        deployment = resource(resources, "Deployment", "-bff")
        pod = deployment["spec"]["template"]
        assert pod["spec"]["automountServiceAccountToken"] is False
        assert pod["spec"]["securityContext"]["seccompProfile"]["type"] == "RuntimeDefault"
        container = pod["spec"]["containers"][0]
        assert container["image"] == "harbor.cta-observatory.org/aai/web-bff:v0.1.0-alpha.1"
        assert container["securityContext"]["allowPrivilegeEscalation"] is False
        assert container["readinessProbe"]["httpGet"]["port"] == "management"
        env = {e["name"]: e for e in container["env"]}
        assert env["REDIS_PASSWORD"]["valueFrom"]["secretKeyRef"]["name"] == "test-redis"
        assert env["SPRING_CONFIG_ADDITIONAL_LOCATION"]["value"].startswith("file:")
        ingress = resource(resources, "Ingress", "ctao-data-explorer")
        assert all(
            not p["backend"]["service"]["name"].endswith("-bff")
            for r in ingress["spec"]["rules"]
            for p in r["http"]["paths"]
        )


def test_redis_is_dedicated_and_isolated():
    with allure.step("Session Redis uses credentials and accepts only BFF traffic"):
        resources = render(*ENABLED)
        redis = resource(resources, "Deployment", "-bff-redis")
        container = redis["spec"]["template"]["spec"]["containers"][0]
        assert "--requirepass" in container["args"][0]
        assert container["env"][0]["valueFrom"]["secretKeyRef"]["name"] == "test-redis"
        assert container["readinessProbe"]["exec"]
        policy = resource(resources, "NetworkPolicy", "-bff-redis")["spec"]
        assert policy["egress"] == []
        bff = resource(resources, "Deployment", "-bff")
        assert policy["ingress"][0]["from"][0]["podSelector"] == bff["spec"]["selector"]
        bff_policy = resource(resources, "NetworkPolicy", "-bff")["spec"]
        assert bff_policy["egress"][1]["to"][0]["podSelector"] == redis["spec"]["selector"]
        backend = resource(resources, "Deployment", "-backend")
        upstream_selector = bff_policy["egress"][2]["to"][0]["podSelector"]
        assert set(upstream_selector) == {"matchLabels"}
        assert (
            upstream_selector["matchLabels"].items()
            <= backend["spec"]["template"]["metadata"]["labels"].items()
        )
        assert (
            "explorer-download"
            not in resource(resources, "ConfigMap", "-bff-integration")["data"]["application.yaml"]
        )


def test_config_change_rolls_bff():
    with allure.step("Configuration changes alter the Deployment checksum"):
        first = render(*ENABLED)
        second = render(*ENABLED, "--set", "bff.config.allowedOrigins=https://other.example.org")

        def checksum(resources):
            return resource(resources, "Deployment", "-bff")["spec"]["template"]["metadata"][
                "annotations"
            ]["checksum/bff-config"]

        assert checksum(first) != checksum(second)
        assert checksum(first) == checksum(render(*ENABLED))


@pytest.mark.parametrize(
    "override",
    [
        "bff.ingress.enabled=true",
        "bff.redis.enabled=true",
        "bff.autoscaling.enabled=true",
        "bff.networkPolicy.enabled=true",
        "bff.secrets.existingSecret=",
        "bffIntegration.redisSecret=",
    ],
)
def test_invalid_settings_fail(override):
    with allure.step("Reject unsafe or incomplete BFF configuration"):
        with pytest.raises(subprocess.CalledProcessError):
            render(*ENABLED, "--set", override)


def test_missing_integration_configmap_fails():
    with allure.step("Unadapted BFF resources are rejected instead of passed through"):
        spec = importlib.util.spec_from_file_location(
            "bff_post_renderer", ROOT / "chart/bff-post-renderer.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        bff = {"metadata": {"labels": {"helm.sh/chart": "web-bff-0.1.0-alpha.1"}}}
        with pytest.raises(ValueError, match="Missing BFF integration"):
            module.adapt([bff])
        other = {"metadata": {"labels": {"helm.sh/chart": "other-1.0.0"}}}
        assert module.adapt([other]) == [other]


def test_standalone_subchart_render_fails():
    with allure.step("Rendering the BFF subchart without the integration ConfigMap is rejected"):
        result = subprocess.run(
            [
                str(HELM),
                "template",
                "test",
                str(next((ROOT / "chart/charts").glob("web-bff-*.tgz"))),
                "--post-renderer",
                str(ROOT / "chart/bff-post-renderer.py"),
                "--set",
                "secrets.existingSecret=test-bff",
                "--set",
                "config.iamIssuerUri=https://iam.example.org",
                "--set",
                "config.allowedOrigins=https://explorer.example.org",
                "--set",
                "config.postLogoutRedirectUri=https://explorer.example.org",
            ],
            capture_output=True,
            text=True,
        )
        assert result.returncode != 0
        assert "Missing BFF integration configuration" in result.stderr
