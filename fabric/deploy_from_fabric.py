"""Run from a separate Fabric setup cell, with private values filled in.

Creates separately named parameterized items; never replaces the original pilot.
No secret leaves Fabric. Source templates are pinned to an immutable Git commit.
The default does NOT run exports or enable a schedule.
"""
import base64
import json
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import notebookutils
import requests

# Fill these locally, not in the public repository.
SOURCE_COMMIT = ""
WORKSPACE_ID = ""
LAKEHOUSE_ID = ""
ENVIRONMENT = "test"
OUTPUT_PATH = "Files/TV-Display"
CONFIG_JSON = ""
RUN_EXPORT_TEST = False
ENABLE_SCHEDULE_AFTER_TEST = False
NOTEBOOK_NAME = "NB_TV_Display_Export_Parameterized"
PIPELINE_NAME = "PL_TV_Display_Export_Parameterized"


def deploy():
    if not re.fullmatch(r"[a-f0-9]{40}", SOURCE_COMMIT):
        raise ValueError("Pin SOURCE_COMMIT to a reviewed 40-character commit hash")
    for value in [WORKSPACE_ID, LAKEHOUSE_ID]:
        if not re.fullmatch(r"[a-f0-9-]{36}", value):
            raise ValueError("Supply destination GUIDs")
    config = json.loads(CONFIG_JSON)
    if config.get("environment") != ENVIRONMENT:
        raise ValueError("Config environment mismatch")
    if OUTPUT_PATH != "Files/TV-Display":
        # Explicit review keeps this bootstrap scoped to the requested folder.
        raise ValueError("Review the setup cell before changing OUTPUT_PATH")
    root = f"abfss://{WORKSPACE_ID}@onelake.dfs.fabric.microsoft.com/{LAKEHOUSE_ID}/{OUTPUT_PATH}"
    config_path = f"{root}/config/reports.{ENVIRONMENT}.json"
    deployment_path = f"{root}/config/deployment.{ENVIRONMENT}.json"
    previous = json.loads(notebookutils.fs.head(deployment_path, 65536)) if notebookutils.fs.exists(deployment_path) else {}
    record = {**previous, "environment": ENVIRONMENT, "sourceCommit": SOURCE_COMMIT}

    def call(method, url, body=None):
        if urlsplit(url).hostname != "api.fabric.microsoft.com" or not url.startswith("https://"):
            raise ValueError("Unexpected Fabric API URL")
        response = requests.request(method, url, json=body, timeout=90, allow_redirects=False,
                                    headers={"Authorization": "Bearer " + notebookutils.credentials.getToken("pbi")})
        if not 200 <= response.status_code < 300:
            try:
                code = response.json().get("errorCode", "")
            except Exception:
                code = ""
            raise RuntimeError(f"Fabric {method} failed: HTTP {response.status_code} {code}")
        return response

    base = f"https://api.fabric.microsoft.com/v1/workspaces/{WORKSPACE_ID}"
    items, next_url = [], base + "/items"
    while next_url:
        data = call("GET", next_url).json()
        items.extend(data.get("value", []))
        next_url = data.get("continuationUri")

    def existing(name, kind, recorded_key):
        found = [item for item in items if item.get("displayName") == name and item.get("type") == kind]
        if found and (len(found) != 1 or found[0]["id"] != record.get(recorded_key)):
            raise RuntimeError(f"An untracked item named {name} already exists; review it before any update")
        return found[0]["id"] if found else None

    notebook_id = existing(NOTEBOOK_NAME, "Notebook", "notebookId")
    pipeline_id = existing(PIPELINE_NAME, "DataPipeline", "pipelineId")

    source_root = f"https://raw.githubusercontent.com/kabirutd/RaspberryPie-Display/{SOURCE_COMMIT}/fabric/"
    def source(name):
        response = requests.get(source_root + name, timeout=60)
        response.raise_for_status()
        return response.json()

    notebook = source("NB_TV_Display_Export_Pilot.ipynb")
    defaults = {}
    parameter_cell = next(cell for cell in notebook["cells"] if "parameters" in cell.get("metadata", {}).get("tags", []))
    exec("".join(parameter_cell["source"]), {}, defaults)
    defaults.update({"environment": ENVIRONMENT, "config_workspace_id": WORKSPACE_ID,
                     "config_lakehouse_id": LAKEHOUSE_ID,
                     "config_files_path": f"{OUTPUT_PATH}/config/reports.{ENVIRONMENT}.json",
                     "output_workspace_id": WORKSPACE_ID, "output_lakehouse_id": LAKEHOUSE_ID,
                     "output_files_path": OUTPUT_PATH})
    parameter_cell["source"] = [f"{key} = {value!r}\n" for key, value in defaults.items()]
    notebookutils.fs.mkdirs(root + "/config")
    notebookutils.fs.put(config_path, json.dumps(config, indent=2), True)

    def save_record():
        notebookutils.fs.put(deployment_path, json.dumps(record, indent=2), True)

    if notebook_id:
        # Only a previously tracked item created by this bootstrap is updated.
        notebookutils.notebook.updateDefinition(NOTEBOOK_NAME, notebook, workspaceId=WORKSPACE_ID)
    else:
        item = notebookutils.notebook.create(NOTEBOOK_NAME, description="Parameterized report PNG export to OneLake", content=notebook, workspaceId=WORKSPACE_ID)
        notebook_id = item.id
        record["notebookId"] = notebook_id
        save_record()

    pipeline = source("pipeline-content.template.json")
    properties = pipeline["properties"]
    for key, value in defaults.items():
        properties["parameters"][key]["defaultValue"] = value
    properties["parameters"]["mode"]["defaultValue"] = "export"
    properties["activities"][0]["typeProperties"].update({"notebookId": notebook_id, "workspaceId": WORKSPACE_ID})
    parts = [{"path": "pipeline-content.json", "payloadType": "InlineBase64",
              "payload": base64.b64encode(json.dumps(pipeline).encode()).decode()}]
    if pipeline_id:
        response = call("POST", base + f"/dataPipelines/{pipeline_id}/updateDefinition", {"definition": {"parts": parts}})
    else:
        response = call("POST", base + "/dataPipelines", {"displayName": PIPELINE_NAME,
                        "description": "Daily image exports to OneLake; no ingestion dependency", "definition": {"parts": parts}})
    if response.status_code == 202:
        location = response.headers["Location"]
        for _ in range(60):
            operation = call("GET", location).json()
            if operation.get("status") == "Succeeded":
                break
            if operation.get("status") in {"Failed", "Cancelled"}:
                raise RuntimeError("Pipeline deployment operation failed")
            time.sleep(5)
        else:
            raise RuntimeError("Pipeline deployment timed out")
    if not pipeline_id:
        for _ in range(12):
            found = [item for item in call("GET", base + "/dataPipelines").json().get("value", []) if item["displayName"] == PIPELINE_NAME]
            if found:
                pipeline_id = found[0]["id"]
                break
            time.sleep(5)
        if not pipeline_id:
            raise RuntimeError("Created pipeline not visible yet; review workspace")
        record["pipelineId"] = pipeline_id
        save_record()
    print("Created/updated tracked parameterized notebook and pipeline; original pilot unchanged.")
    validation = notebookutils.notebook.run(NOTEBOOK_NAME, 900, {"mode": "validate"}, WORKSPACE_ID)
    record["validationResult"] = json.loads(validation)
    save_record()
    print("Page validation succeeded.")
    if RUN_EXPORT_TEST:
        record["exportResult"] = json.loads(notebookutils.notebook.run(NOTEBOOK_NAME, 7200, {"mode": "export"}, WORKSPACE_ID))
        save_record()
        print("PNG export test succeeded:", json.dumps(record["exportResult"]))
    if ENABLE_SCHEDULE_AFTER_TEST:
        if not RUN_EXPORT_TEST or "exportResult" not in record:
            raise ValueError("A successful current export test is required before enabling the daily schedule")
        schedule_url = base + f"/items/{pipeline_id}/jobs/Pipeline/schedules"
        body = {"enabled": True, "configuration": {"type": "Daily", "times": ["06:15"],
                "localTimeZoneId": "Central Standard Time",
                "startDateTime": (datetime.now(timezone.utc) + timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "endDateTime": (datetime.now(timezone.utc) + timedelta(days=3650)).strftime("%Y-%m-%dT%H:%M:%SZ")}}
        if record.get("scheduleId"):
            response = call("PATCH", schedule_url + "/" + record["scheduleId"], body)
        else:
            response = call("POST", schedule_url, body)
            record["scheduleId"] = response.json()["id"]
        record["schedule"] = {"enabled": True, "time": "06:15", "zone": "Central Standard Time"}
        save_record()
        print("Daily schedule enabled: 06:15 Central, no ingestion dependency.")
    print("Deployment record:", deployment_path)
    return record


if __name__ == "__main__":
    deployment_result = deploy()
