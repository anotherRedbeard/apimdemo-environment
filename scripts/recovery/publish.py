#!/usr/bin/env python3
"""Prepare an isolated APIOps recovery copy without modifying saved artifacts."""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


SECRET_SOURCES = {
    "655686af217d201b1c89ecc2": "APPINSIGHTS_LOGGER_KEY",
    "aadb2c-audience": "B2C_AUDIENCE",
    "aadb2c-tenant-id": "B2C_TENANT_ID",
    "allowed-ip-address": "ALLOWED_IP_ADDRESS",
    "AzureOpenAIKey": "AZURE_OPENAI_KEY",
    "entraid-backend-audience": "ENTRAID_BACKEND_AUDIENCE",
    "entraid-tenant": "ENTRAID_TENANT",
    "entraid-tenant-group-allCompany-id": "ENTRAID_TENANT_GROUP_ALLCOMPANY_ID",
    "FrontDoorId": "FRONT_DOOR_ID",
}


def read_json(path):
    return json.loads(path.read_text())


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n")
    path.chmod(0o600)


def active_policy(text):
    return re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)


def named_references(text):
    return set(re.findall(r"\{\{([^{}]+)\}\}", text))


def ordered_backends(destination):
    remaining = {
        path.parent.name: (path, read_json(path))
        for path in (destination / "backends").glob("*/backendInformation.json")
    }
    ordered = []
    completed = set()
    while remaining:
        ready = [
            name for name, (_, data) in remaining.items()
            if {
                service["id"].rsplit("/", 1)[-1]
                for service in data["properties"].get("pool", {}).get("services", [])
            } <= completed
        ]
        if not ready:
            raise ValueError("Missing or cyclic backend pool dependencies: " + ", ".join(sorted(remaining)))
        for name in sorted(ready):
            ordered.append(remaining.pop(name)[0])
            completed.add(name)
    return ordered


def prepare(source, destination, values):
    shutil.copytree(source, destination)
    report = {"omittedNamedValues": [], "detachedSubscriptions": [], "changes": []}
    available_names = set()
    extra_values = json.loads(values.get("RECOVERY_NAMED_VALUES_JSON") or "{}")

    for path in (destination / "named values").glob("*/namedValueInformation.json"):
        data = read_json(path)
        properties = data["properties"]
        name = path.parent.name
        value = extra_values.get(name, values.get(SECRET_SOURCES.get(name, "")))
        if name == "66672b71463461136c78195a":
            value = "SystemAssigned"
        if value:
            properties.pop("keyVault", None)
            properties["value"] = value
        if properties.get("secret") and not properties.get("value") and not properties.get("keyVault"):
            report["omittedNamedValues"].append(name)
            path.unlink()
            continue
        available_names.add(properties["displayName"])
        write_json(path, data)

    # Exported credentials sometimes reference the named-value ID instead of its display name.
    logger = destination / "loggers/EventHubLogger1/loggerInformation.json"
    if logger.exists():
        data = read_json(logger)
        data["properties"]["credentials"]["identityClientId"] = "SystemAssigned"
        write_json(logger, data)

    missing = {}
    for path in destination.rglob("*.xml"):
        refs = named_references(active_policy(path.read_text())) - available_names
        if refs:
            missing[str(path.relative_to(destination))] = sorted(refs)

    # Unrecoverable, unused Function backends must not prevent restoring unrelated APIs.
    for path in (destination / "backends").glob("*/backendInformation.json"):
        data = read_json(path)
        refs = named_references(json.dumps(data)) - available_names
        if refs:
            name = path.parent.name
            used = any(
                re.search(r'backend-id="' + re.escape(name) + r'"', active_policy(p.read_text()))
                for p in destination.rglob("*.xml")
            )
            if used:
                missing[str(path.relative_to(destination))] = sorted(refs)
            else:
                path.unlink()
                report["changes"].append("Omitted backend with missing credentials: " + name)

    if missing:
        raise ValueError("Missing named-value dependencies: " + json.dumps(missing, sort_keys=True))

    for path in (destination / "subscriptions").glob("*/subscriptionInformation.json"):
        data = read_json(path)
        if data["properties"].pop("ownerId", None):
            report["detachedSubscriptions"].append(path.parent.name)
        write_json(path, data)

    for path in (destination / "products").glob("*/productInformation.json"):
        data = read_json(path)
        properties = data["properties"]
        if properties.get("subscriptionsLimit"):
            count = sum(
                read_json(subscription)["properties"]["scope"].endswith("/products/" + path.parent.name)
                for subscription in (destination / "subscriptions").glob("*/subscriptionInformation.json")
            )
            if count > properties["subscriptionsLimit"]:
                properties["subscriptionsLimit"] = count
                write_json(path, data)
                report["changes"].append("Temporarily increasing subscription creation limit: " + path.parent.name)

    # These overrides contain stale service names in the original environment configuration.
    service_id = (
        f"/subscriptions/{values['AZURE_SUBSCRIPTION_ID']}"
        f"/resourceGroups/{values['AZURE_RESOURCE_GROUP_NAME']}"
        f"/providers/Microsoft.ApiManagement/service/{values['API_MANAGEMENT_SERVICE_NAME']}"
    )
    for path in destination.rglob("*Information.json"):
        data = read_json(path)
        properties = data.get("properties", {})
        if properties.get("loggerId"):
            properties["loggerId"] = service_id + "/loggers/" + properties["loggerId"].rsplit("/", 1)[-1]
            write_json(path, data)

    group = destination / "groups/65b3d62ffc4d0a201b6ecb9c/groupInformation.json"
    if group.exists():
        tenant = values.get("ENTRAID_TENANT", "")
        group_id = values.get("ENTRAID_TENANT_GROUP_ALLCOMPANY_ID", "")
        if not tenant or not group_id:
            raise ValueError("External group restoration requires tenant and group configuration.")
        data = read_json(group)
        data["properties"]["externalId"] = (
            group_id if group_id.startswith("aad://") else f"aad://{tenant}/groups/{group_id}"
        )
        write_json(group, data)

    # This OAuth test-console server was not exported. Gateway policies are left unchanged.
    for path in (destination / "apis").glob("*/apiInformation.json"):
        data = read_json(path)
        auth = data["properties"].get("authenticationSettings", {})
        if auth.get("oAuth2", {}).get("authorizationServerId") == "aadb2c-oauth-ping":
            auth.pop("oAuth2")
            write_json(path, data)
            report["changes"].append("Deferred missing B2C OAuth test-console configuration: " + path.parent.name)

    # WSDL imports generate new operation GUIDs; the export contains no GUID-to-operation mapping.
    for specification in (destination / "apis").glob("*/specification.wsdl"):
        for policy in specification.parent.glob("operations/*/policy.xml"):
            report["changes"].append(
                "Deferred unmappable SOAP operation policy: "
                + specification.parent.name + "/" + policy.parent.name
            )
            policy.unlink()

    ordered_backends(destination)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publisher")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if not args.dry_run and not args.publisher:
        parser.error("--publisher is required unless --dry-run is selected")

    source = Path(__file__).resolve().parents[2] / "apimartifacts"
    with tempfile.TemporaryDirectory(prefix="apim-recovery-") as directory:
        destination = Path(directory) / "apimartifacts"
        report = prepare(source, destination, os.environ)
        print(json.dumps(report, indent=2), flush=True)
        if args.dry_run:
            print("Recovery preparation passed; no APIM configuration was changed.")
            return
        environment = os.environ.copy()
        environment["API_MANAGEMENT_SERVICE_OUTPUT_FOLDER_PATH"] = str(destination)
        environment["ARM_API_VERSION"] = "2024-05-01"
        environment["Logging__LogLevel__Default"] = "Information"
        for key in ("COMMIT_ID", "CONFIGURATION_YAML_PATH", "AZURE_CLIENT_SECRET"):
            environment.pop(key, None)
        token = subprocess.run(
            ["az", "account", "get-access-token", "--resource", "https://management.azure.com/",
             "--query", "accessToken", "-o", "tsv"],
            check=True, capture_output=True, text=True,
        ).stdout.strip()
        environment["AZURE_BEARER_TOKEN"] = token
        if os.environ.get("GITHUB_ACTIONS") == "true":
            print("::add-mask::" + token, flush=True)
        # This APIOps release publishes pools concurrently with their members on an empty service.
        root = (
            f"https://management.azure.com/subscriptions/{environment['AZURE_SUBSCRIPTION_ID']}"
            f"/resourceGroups/{environment['AZURE_RESOURCE_GROUP_NAME']}"
            f"/providers/Microsoft.ApiManagement/service/{environment['API_MANAGEMENT_SERVICE_NAME']}"
        )
        for path in ordered_backends(destination):
            print("Preparing backend dependency: " + path.parent.name, flush=True)
            subprocess.run(
                ["az", "rest", "--method", "put", "--url",
                 root + "/backends/" + path.parent.name + "?api-version=" + environment["ARM_API_VERSION"],
                 "--body", "@" + str(path), "-o", "none"],
                check=True,
            )
        try:
            subprocess.run([str(Path(args.publisher).resolve())], env=environment, check=True)
        finally:
            # Ownerless subscriptions share the per-user creation limit; restore it after the import.
            for path in (source / "products").glob("*/productInformation.json"):
                limit = read_json(path)["properties"].get("subscriptionsLimit")
                prepared = destination / path.relative_to(source)
                if limit and read_json(prepared)["properties"].get("subscriptionsLimit") != limit:
                    subprocess.run(
                        ["az", "rest", "--method", "patch", "--url",
                         root + "/products/" + path.parent.name + "?api-version=" + environment["ARM_API_VERSION"],
                         "--body", json.dumps({"properties": {"subscriptionsLimit": limit}}), "-o", "none"],
                        check=True,
                    )


if __name__ == "__main__":
    main()
