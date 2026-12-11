"""Build portable notebook/pipeline artifacts and a private, environment-specific bundle.

Run with --help. The input is the JSON downloaded from docs/requirements-form.html.
No authentication or network operations occur here.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from export_engine import guid, lake_path, normalize_requirements, relative_path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent

DEFAULTS = {
    "environment": "test", "mode": "validate",
    "config_workspace_id": "", "config_lakehouse_id": "",
    "config_files_path": "Files/TV-Display/config/reports.test.json",
    "output_workspace_id": "", "output_lakehouse_id": "",
    "output_files_path": "Files/TV-Display", "source_workspace_override": "",
    "report_overrides_json": "{}", "upstream_ready": "false",
    "export_timeout_seconds": "1200", "poll_seconds": "10", "pipeline_run_id": "",
    "auth_mode": "notebook", "tenant_id": "", "client_id": "",
    "key_vault_url": "", "client_secret_name": "",
    "freshness_required": "true", "freshness_timezone": "America/Chicago",
    "freshness_wait_seconds": "600", "freshness_poll_seconds": "30",
    "freshness_retry_enabled": "true", "freshness_retry_cutoff": "09:00",
    "freshness_retry_delay_seconds": "900",
    "freshness_override": "false", "freshness_override_reason": "", "pipeline_id": "",
    "freshness_final_fallback_enabled": "false", "freshness_final_fallback_max_age_days": "2",
    "refresh_models_before_export": "false",
}

RUNTIME = '''import json
import notebookutils

# Nothing here changes tenant settings or sends images to piSignage.
if auth_mode == "notebook":
    def get_powerbi_token():
        return notebookutils.credentials.getToken("pbi")
elif auth_mode == "service_principal":
    # Attach an environment containing msal if it is not already installed.
    import msal
    if not all([tenant_id, client_id, key_vault_url, client_secret_name]):
        raise ValueError("Supply approved identity and Key Vault references, never a literal secret")
    secret = notebookutils.credentials.getSecret(key_vault_url, client_secret_name)
    app = msal.ConfidentialClientApplication(
        client_id=client_id,
        authority="https://login.microsoftonline.com/" + guid(tenant_id, "Tenant"),
        client_credential=secret,
    )
    def get_powerbi_token():
        token = app.acquire_token_for_client(scopes=["https://analysis.windows.net/powerbi/api/.default"])
        if "access_token" not in token:
            raise ExportError("Power BI authentication failed; inspect private identity configuration")
        return token["access_token"]
else:
    raise ValueError("auth_mode must be notebook or service_principal")

config_uri = lake_path(config_workspace_id, config_lakehouse_id, config_files_path)
output_uri = lake_path(output_workspace_id, output_lakehouse_id, output_files_path)
store = OneLakeStore(notebookutils.fs, output_uri)
config = store.read_json(config_uri)
overrides = json.loads(report_overrides_json)
if not isinstance(overrides, dict):
    raise ValueError("report_overrides_json must be an object")
# Verify the actual Fabric job metadata, rather than trusting a caller-supplied
# trigger label. A scheduled job cannot request the manual freshness override.
manual_run_verified = False
if mode == "export" and not as_bool(freshness_required):
    freshness_override = True
    freshness_override_reason = str(freshness_override_reason).strip() or "Manual recovery: freshness_required=false"
if as_bool(freshness_override):
    import requests
    metadata_url = ("https://api.fabric.microsoft.com/v1/workspaces/" +
                    guid(output_workspace_id) + "/items/" + guid(pipeline_id) +
                    "/jobs/instances/" + guid(pipeline_run_id))
    metadata_response = requests.get(metadata_url, timeout=60, allow_redirects=False,
        headers={"Authorization": "Bearer " + get_powerbi_token()})
    if metadata_response.status_code != 200:
        raise ExportError("Cannot verify manual invocation; freshness override blocked")
    manual_run_verified = metadata_response.json().get("invokeType") == "Manual"
result = run_exports(
    config, PowerBIClient(get_powerbi_token), store,
    mode=mode, upstream_ready=upstream_ready, environment=environment,
    source_workspace_override=source_workspace_override, report_overrides=overrides,
    timeout_seconds=export_timeout_seconds, poll_seconds=poll_seconds,
    pipeline_run_id=pipeline_run_id,
    freshness_required=freshness_required, freshness_timezone=freshness_timezone,
    freshness_wait_seconds=freshness_wait_seconds, freshness_poll_seconds=freshness_poll_seconds,
    freshness_retry_enabled=freshness_retry_enabled, freshness_retry_cutoff=freshness_retry_cutoff,
    freshness_retry_delay_seconds=freshness_retry_delay_seconds,
    freshness_override=freshness_override, freshness_override_reason=freshness_override_reason,
    manual_run_verified=manual_run_verified,
    freshness_final_fallback_enabled=freshness_final_fallback_enabled,
    freshness_final_fallback_max_age_days=freshness_final_fallback_max_age_days,
    refresh_models_before_export=refresh_models_before_export,
)
print(json.dumps(result, indent=2))
notebookutils.notebook.exit(json.dumps(result))
'''


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def notebook(parameters):
    def code(source, tags=None):
        return {"cell_type": "code", "execution_count": None, "outputs": [],
                "metadata": {"tags": tags or [], "microsoft": {"language": "python"}},
                "source": source.splitlines(keepends=True)}
    return {
        "nbformat": 4, "nbformat_minor": 5,
        "metadata": {"kernelspec": {"name": "synapse_pyspark", "display_name": "Synapse PySpark"},
                     "language_info": {"name": "python"}},
        "cells": [
            {"cell_type": "markdown", "metadata": {}, "source": [
                "# Daily Power BI page images to OneLake\n",
                "Import this notebook into Fabric. Confirm the next cell is marked as a parameter cell.\n",
                "Default mode is `validate`: page discovery only, no exports or OneLake writes.\n",
                "Set `mode=export` only after validation. If upstream readiness is required, pass\n",
                "`upstream_ready=true` only after a successful dependency or confirmed manual test.\n",
                "This notebook does not create a schedule or deploy a piSignage playlist.\n",
            ]},
            code("# Fabric parameter cell — toggle as parameter cell after import if needed.\n" + "\n".join(
                f"{key} = {value!r}" for key, value in parameters.items()) + "\n", ["parameters"]),
            code((HERE / "export_engine.py").read_text(encoding="utf-8")),
            code(RUNTIME),
        ],
    }


def pipeline(parameters, notebook_workspace_id="__NOTEBOOK_WORKSPACE_ID__", notebook_id="__NOTEBOOK_ID__"):
    params = {key: {"type": "String", "defaultValue": value} for key, value in parameters.items()}
    # Fabric can interpret JSON-looking string values (for example "{}") as objects.
    # Explicit conversion keeps the notebook's parameter contract as strings.
    activity_params = {key: {"value": {"value": f"@string(pipeline().parameters.{key})", "type": "Expression"},
                             "type": "string"} for key in parameters}
    activity_params["pipeline_run_id"] = {"value": {"value": "@pipeline().RunId", "type": "Expression"}, "type": "string"}
    activity_params["pipeline_id"] = {"value": {"value": "@pipeline().Pipeline", "type": "Expression"}, "type": "string"}
    return {"properties": {
        "description": "Validate or export configured report pages to OneLake; no piSignage delivery yet.",
        "parameters": params,
        "activities": [{
            "name": "Export_Report_Images_To_OneLake", "type": "TridentNotebook", "dependsOn": [],
            "policy": {"timeout": "0.03:00:00", "retry": 3, "retryIntervalInSeconds": 900,
                       "retryConditions": {"type": "Expression", "value": "@contains(activity('Export_Report_Images_To_OneLake').Error.Message, 'TV_DISPLAY_STALE_RETRYABLE:')"},
                       "secureInput": True, "secureOutput": True},
            "typeProperties": {"notebookId": notebook_id, "workspaceId": notebook_workspace_id,
                               "parameters": activity_params},
        }], "concurrency": 1,
    }}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requirements", type=Path)
    parser.add_argument("--workspace-id")
    parser.add_argument("--lakehouse-id")
    parser.add_argument("--output-path", default="Files/TV-Display")
    parser.add_argument("--environment", default="test")
    parser.add_argument("--notebook-id", default="__NOTEBOOK_ID__")
    parser.add_argument("--out", type=Path, default=ROOT / "local")
    parser.add_argument("--templates-only", action="store_true")
    args = parser.parse_args()
    write_json(HERE / "NB_TV_Display_Export_Pilot.ipynb", notebook(DEFAULTS))
    write_json(HERE / "pipeline-content.template.json", pipeline(DEFAULTS))
    if args.templates_only:
        print("Portable notebook and pipeline template generated")
        return
    if not args.requirements or not args.workspace_id or not args.lakehouse_id:
        parser.error("Supply --requirements, --workspace-id, and --lakehouse-id")
    if not args.environment.replace("-", "").isalnum():
        parser.error("Use a simple environment name")
    workspace, lakehouse = guid(args.workspace_id), guid(args.lakehouse_id)
    path = relative_path(args.output_path)
    original = json.loads(args.requirements.read_text(encoding="utf-8-sig"))
    images = normalize_requirements(original)
    config_path = f"{path}/config/reports.{args.environment}.json"
    parameters = {**DEFAULTS, "environment": args.environment,
                  "config_workspace_id": workspace, "config_lakehouse_id": lakehouse,
                  "config_files_path": config_path, "output_workspace_id": workspace,
                  "output_lakehouse_id": lakehouse, "output_files_path": path}
    normalized = {"documentType": "vinson-report-image-config", "schemaVersion": 1,
                  "environment": args.environment,
                  "requireUpstreamSuccess": original.get("settings", {}).get("waitForIngestion", "Yes"),
                  "settings": original.get("settings", {}), "images": images}
    if "freshnessChecks" in original:
        normalized["freshnessChecks"] = original["freshnessChecks"]
    write_json(args.out / "config" / f"reports.{args.environment}.json", normalized)
    write_json(args.out / "vinson-power-bi-images-requirements.json", original)
    write_json(args.out / "NB_TV_Display_Export_Pilot.ipynb", notebook(parameters))
    write_json(args.out / "pipeline-content.json", pipeline(parameters, workspace, args.notebook_id))
    write_json(args.out / "pipeline-parameters.json", parameters)
    write_json(args.out / "schedule-plan.json", {
        "dailyTime": original.get("settings", {}).get("dailyTime", ""),
        "timeZone": original.get("settings", {}).get("timeZone", ""),
        "runDays": original.get("settings", {}).get("runDays", ""),
        "enabled": False,
        "note": "Enable the Fabric schedule after page validation and a successful pipeline export test",
    })
    summary = {
        "environment": args.environment, "imageCount": len(images),
        "sourceReportCount": len({(r['workspaceId'], r['reportId']) for r in images}),
        "outputUri": lake_path(workspace, lakehouse, path),
        "configUri": lake_path(workspace, lakehouse, config_path),
        "liveDeploymentPerformed": False, "imagesExported": False,
    }
    write_json(args.out / "bundle-summary.json", summary)
    print(json.dumps({"imageCount": len(images), "sourceReportCount": summary["sourceReportCount"],
                      "privateBundle": str(args.out.resolve()), "liveDeploymentPerformed": False}, indent=2))


if __name__ == "__main__":
    main()
