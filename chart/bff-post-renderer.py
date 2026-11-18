#!/usr/bin/env python3
"""Adapt the pinned BFF manifests without replacing upstream resources."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

MARKER = "explorer.ctao.org/bff-adapter"


def yaml_integer(value):
    number = value.replace("_", "")
    # Kubernetes reads legacy YAML octal modes; yq otherwise treats 0755 as 755.
    base = 10
    if re.fullmatch(r"[+-]?0[0-7]+", number):
        base = 8
    elif re.match(r"[+-]?0[xob]", number):
        base = 0
    return int(number, base)


def checksum(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def adapt(resources):
    integrations = [r for r in resources if MARKER in r.get("metadata", {}).get("annotations", {})]
    if not integrations:
        if any(
            str(r.get("metadata", {}).get("labels", {}).get("helm.sh/chart", "")).startswith(
                "web-bff-"
            )
            for r in resources
        ):
            raise ValueError("Missing BFF integration configuration")
        return resources
    if len(integrations) != 1 or integrations[0]["kind"] != "ConfigMap":
        raise ValueError("Expected one BFF integration ConfigMap")
    integration = integrations[0]
    config = json.loads(integration["metadata"]["annotations"][MARKER])
    name = config["name"]

    def find(kind):
        matches = [r for r in resources if r.get("kind") == kind and r["metadata"]["name"] == name]
        if len(matches) != 1:
            raise ValueError(f"Expected one BFF {kind}")
        return matches[0]

    deployment = find("Deployment")
    service = find("Service")
    if service["spec"].get("type", "ClusterIP") != "ClusterIP":
        raise ValueError("BFF Service must be internal")
    for resource in resources:
        if resource.get("kind") == "Ingress":
            for rule in resource.get("spec", {}).get("rules", []):
                if any(
                    p.get("backend", {}).get("service", {}).get("name") == name
                    for p in rule.get("http", {}).get("paths", [])
                ):
                    raise ValueError("BFF must have no Ingress routes")
    pod = deployment["spec"]["template"]
    containers = pod["spec"]["containers"]
    if len(containers) != 1 or containers[0]["name"] != config["container"]:
        raise ValueError("Unexpected BFF containers")
    container = containers[0]
    env_config = find("ConfigMap")
    env_config["data"].update({"REDIS_HOST": config["redisHost"], "REDIS_SSL": "false"})
    container["env"] = [
        {
            "name": "SPRING_CONFIG_ADDITIONAL_LOCATION",
            "value": "file:/etc/explorer-bff/application.yaml",
        },
        {
            "name": "REDIS_PASSWORD",
            "valueFrom": {"secretKeyRef": {"name": config["redisSecret"], "key": "redis-password"}},
        },
    ]
    pod["spec"]["automountServiceAccountToken"] = False
    pod["spec"].setdefault("volumes", []).append(
        {"name": "explorer-bff", "configMap": {"name": integration["metadata"]["name"]}}
    )
    container.setdefault("volumeMounts", []).append(
        {"name": "explorer-bff", "mountPath": "/etc/explorer-bff", "readOnly": True}
    )
    pod["metadata"].setdefault("annotations", {})["checksum/bff-config"] = checksum(
        [integration["data"], env_config["data"]]
    )
    return resources


def main():
    try:
        yq = (
            os.environ.get("YQ")
            or shutil.which("yq")
            or str(Path(__file__).resolve().parent.parent / ".toolkit/bin/yq")
        )
        parsed = subprocess.run(
            [
                yq,
                "eval-all",
                "-o=json",
                "-I=0",
                '[.] | {"documents": ., "integers": [.. | select(tag == "!!int") | {"path": path, "value": to_string}]}',
                "-",
            ],
            input=sys.stdin.read(),
            capture_output=True,
            text=True,
            check=True,
        )
        parsed = json.loads(parsed.stdout)
        resources = parsed["documents"]
        for integer in parsed["integers"]:
            parent = resources
            for key in integer["path"][:-1]:
                parent = parent[key]
            parent[integer["path"][-1]] = yaml_integer(integer["value"])
        resources = [r for r in resources if r is not None]
        resources = adapt(resources)
        # Kubernetes selects its JSON parser when a stream starts with '{'.
        rendered = subprocess.run(
            [
                yq,
                "-p=json",
                "-o=yaml",
                '.[] | (.. | select(tag == "!!str")) style="double" | splitDoc',
                "-",
            ],
            input=json.dumps(resources),
            capture_output=True,
            text=True,
            check=True,
        )
        sys.stdout.write(rendered.stdout)
    except (ValueError, KeyError, TypeError, OSError, subprocess.CalledProcessError) as error:
        # Parser stderr may include credential-bearing input; only expose safe diagnostics.
        message = (
            "yq failed to parse Helm YAML"
            if isinstance(error, subprocess.CalledProcessError)
            else str(error)
        )
        print(f"Explorer post-renderer: {message}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
