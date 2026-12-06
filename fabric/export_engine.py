"""Power BI page exports to immutable, complete OneLake image sets.

This module is embedded into the generated Fabric notebook. No tenant settings
are changed. Page discovery and validation are read-only; export mode is opt-in.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import tempfile
import time
import uuid
import zipfile
from datetime import datetime, timezone, timedelta
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qs, quote, unquote, urlsplit
from zoneinfo import ZoneInfo

API_ROOT = "https://api.powerbi.com/v1.0/myorg"
MAX_IMAGE_BYTES = 50 * 1024 * 1024


class ExportError(RuntimeError):
    pass


class StaleDataError(ExportError):
    """A valid watermark belongs to an earlier Central business date."""


STALE_RETRY_MARKER = "TV_DISPLAY_STALE_RETRYABLE:"


class MorningRetry:
    """Persist activity attempts across Spark sessions; Fabric owns the wait."""
    def __init__(self, store, pipeline_run_id, cutoff="09:00", delay_seconds=900,
                 now=None):
        self.store = store
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.zone = ZoneInfo("America/Chicago")
        if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", cutoff):
            raise ValueError("Retry cutoff must be HH:MM Central")
        self.hour, self.minute = map(int, cutoff.split(":"))
        self.delay = int(delay_seconds)
        if not 1 <= self.delay <= 3600:
            raise ValueError("Retry delay must be 1–3600 seconds")
        self.key = "freshness-retries/" + guid(pipeline_run_id, "Pipeline run") + ".json"
        current = self.instant()
        previous = store.read_optional(self.key)
        self.record = previous or {"businessDateCentral": current.date().isoformat(),
                                   "attempt": 0, "status": "New"}
        if previous and (previous.get("status") != "Stale" or
                         int(previous["attempt"]) >= 4 or
                         previous["businessDateCentral"] != current.date().isoformat() or
                         current >= self.deadline(current)):
            raise ExportError("Morning retry stopped: cutoff, attempt limit, or prior non-stale attempt")
        self.record.update(attempt=int(self.record["attempt"]) + 1, status="Checking",
                           startedAtUtc=current.astimezone(timezone.utc).isoformat())
        store.put_json(self.key, self.record)

    def instant(self):
        value = self.now()
        if value.tzinfo is None:
            raise ValueError("Retry clock must include a time zone")
        return value.astimezone(self.zone)

    def deadline(self, current):
        return current.replace(hour=self.hour, minute=self.minute, second=0, microsecond=0)

    def stale(self, error):
        current = self.instant()
        eligible = (self.record["attempt"] < 4 and
                    current.date().isoformat() == self.record["businessDateCentral"] and
                    current + timedelta(seconds=self.delay) < self.deadline(current))
        self.record.update(status="Stale" if eligible else "Stopped",
                           checkedAtUtc=current.astimezone(timezone.utc).isoformat())
        self.store.put_json(self.key, self.record)
        if eligible:
            raise StaleDataError(STALE_RETRY_MARKER + " " + str(error)) from None
        raise ExportError("Stale data; morning retry window or attempt limit exhausted") from None

    def completed(self):
        self.record["status"] = "Completed"
        self.store.put_json(self.key, self.record)


def as_bool(value):
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"yes", "true", "1"}:
        return True
    if text in {"no", "false", "0"}:
        return False
    raise ValueError("Expected a yes/no or true/false value")


def guid(value, label="ID"):
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError(f"{label} must be a GUID") from exc


def relative_path(value):
    text = str(value).strip().strip("/")
    if not text or any(char in text for char in "\\:%?#\r\n") or any(
        part in {"", ".", ".."} for part in text.split("/")
    ):
        raise ValueError("Expected a safe relative OneLake path")
    if not text.startswith("Files/"):
        raise ValueError("Output and configuration paths must be under Files/")
    return text


def lake_path(workspace_id, lakehouse_id, path):
    return (
        f"abfss://{guid(workspace_id, 'Destination workspace')}"
        f"@onelake.dfs.fabric.microsoft.com/"
        f"{guid(lakehouse_id, 'Destination Lakehouse')}/{relative_path(path)}"
    )


def report_link(url):
    parts = urlsplit(str(url))
    if parts.scheme != "https" or parts.hostname not in {
        "app.fabric.microsoft.com", "app.powerbi.com"
    }:
        raise ValueError("Use an HTTPS Fabric/Power BI workspace report URL")
    path = [unquote(p) for p in parts.path.split("/") if p]
    if len(path) < 4 or path[0] != "groups" or path[2] != "reports":
        raise ValueError("Use /groups/<workspace>/reports/<report>/<page>, not an app link")
    query = parse_qs(parts.query)
    unsupported = {"filter", "bookmarkguid", "bookmark", "rp:parameter"}
    if any(key.lower() in unsupported for key in query):
        raise ValueError("Move URL filters/bookmarks into explicit export configuration")
    return {
        "workspaceId": guid(path[1], "Report workspace"),
        "reportId": guid(path[3], "Report"),
        "pageId": path[4] if len(path) > 4 else "",
    }


def normalize_requirements(data, source_workspace_override="", report_overrides=None):
    """Convert the downloadable form or a normalized image config to runtime rows.

    Free-text filter descriptions are rejected rather than silently ignored.
    report_overrides maps old report IDs to new IDs or {workspaceId, reportId}.
    """
    if data.get("schemaVersion") != 1 or not isinstance(data.get("images"), list):
        raise ValueError("Expected schemaVersion 1 and an images array")
    if data.get("documentType") not in {
        "warehouse-report-image-requirements", "vinson-report-image-config"
    }:
        raise ValueError("Unsupported requirements document")
    rows, names = [], set()
    if not data["images"] or len(data["images"]) > 200:
        raise ValueError("Configure between 1 and 200 image entries")
    if source_workspace_override:
        source_workspace_override = guid(source_workspace_override, "Source workspace override")
    for index, raw in enumerate(data["images"], 1):
        if not as_bool(raw.get("enabled", True)):
            continue
        link = report_link(raw["reportUrl"]) if raw.get("reportUrl") else {}
        workspace = source_workspace_override or raw.get("workspaceId") or link.get("workspaceId")
        report = raw.get("reportId") or link.get("reportId")
        mapping = (report_overrides or {}).get(str(report))
        if isinstance(mapping, str):
            report = mapping
        elif isinstance(mapping, dict):
            workspace = mapping.get("workspaceId", workspace)
            report = mapping.get("reportId", report)
        filename = str(raw.get("imageName", "")).strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*\.png", filename, flags=re.I):
            raise ValueError(f"Image {index}: use a safe, unique .png filename")
        if filename.lower() in names:
            raise ValueError("Image filenames must be unique, ignoring case")
        names.add(filename.lower())
        filters = raw.get("filters", "")
        if isinstance(filters, str) and filters.strip():
            raise ValueError(
                f"{filename}: free-text filters need review; use exportFilters with API filter syntax"
            )
        if not isinstance(filters, (str, type(None))):
            raise ValueError("filters must be plain text; API filters belong in exportFilters")
        api_filters = raw.get("exportFilters", [])
        if not isinstance(api_filters, list) or len(api_filters) > 1 or any(
            not isinstance(item, str) or not item.strip() for item in api_filters
        ):
            raise ValueError("exportFilters must contain at most one nonempty API filter expression")
        page_id = str(raw.get("pageId") or link.get("pageId") or "").strip()
        page_name = str(raw.get("pageName", "")).strip()
        if not page_id and not page_name:
            raise ValueError(f"{filename}: provide a URL page ID, pageId, or visible pageName")
        bookmark = raw.get("bookmark")
        if bookmark is not None and (
            not isinstance(bookmark, dict) or set(bookmark) - {"name", "state"}
            or len(bookmark) != 1 or not all(isinstance(v, str) and v for v in bookmark.values())
        ):
            raise ValueError("bookmark needs exactly one nonempty name or state")
        identities = raw.get("identities", [])
        if not isinstance(identities, list):
            raise ValueError("identities must be a reviewed Power BI effective-identity array")
        try:
            order, duration = int(raw.get("order", index)), int(raw.get("duration", 10))
        except (TypeError, ValueError) as exc:
            raise ValueError("Order and duration must be whole numbers") from exc
        if order < 0 or duration < 1:
            raise ValueError("Order must be nonnegative and duration must be positive")
        rows.append({
            "workspaceId": guid(workspace, "Report workspace"),
            "reportId": guid(report, "Report"), "pageId": page_id, "pageName": page_name,
            "imageName": filename, "order": order, "duration": duration,
            "exportFilters": api_filters, "bookmark": bookmark, "identities": identities,
        })
    if not rows:
        raise ValueError("At least one image must be enabled")
    return sorted(rows, key=lambda row: (row["order"], row["imageName"].lower()))


def resolve_pages(rows, client):
    cache, result = {}, []
    for row in rows:
        key = (row["workspaceId"], row["reportId"])
        if key not in cache:
            cache[key] = client.pages(*key)
        pages = cache[key]
        if row["pageId"]:
            matches = [p for p in pages if p.get("name") == row["pageId"]]
        else:
            matches = [p for p in pages if p.get("displayName") == row["pageName"]]
        if len(matches) != 1:
            raise ExportError(
                f"{row['imageName']}: page not found or ambiguous; review page IDs after deployment"
            )
        page = matches[0]
        if row["pageName"] and page.get("displayName") != row["pageName"]:
            raise ExportError(f"{row['imageName']}: page ID and visible name disagree")
        result.append({**row, "pageId": page["name"], "pageName": page.get("displayName", "")})
    return result


def export_payload(row):
    page = {"pageName": row["pageId"]}
    if row.get("bookmark"):
        page["bookmark"] = row["bookmark"]
    config = {"pages": [page]}
    if row.get("exportFilters"):
        config["reportLevelFilters"] = [{"filter": expression} for expression in row["exportFilters"]]
    if row.get("identities"):
        config["identities"] = row["identities"]
    return {"format": "PNG", "powerBIReportConfiguration": config}


class PowerBIClient:
    def __init__(self, token_provider, session=None, sleep=time.sleep, clock=time.monotonic):
        if session is None:
            import requests
            session = requests.Session()
        self.token_provider, self.session = token_provider, session
        self.sleep, self.clock = sleep, clock

    def request(self, method, path, payload=None, timeout_seconds=60):
        if not path.startswith("/groups/") or ".." in path:
            raise ValueError("Unexpected Power BI API path")
        auth_retry = False
        for attempt in range(5):
            try:
                response = self.session.request(
                    method, API_ROOT + path,
                    headers={"Authorization": "Bearer " + self.token_provider(), "Accept": "application/json"},
                    json=payload, timeout=timeout_seconds, allow_redirects=False,
                )
            except Exception as exc:
                # Do not resubmit an ambiguous ExportTo request after a timeout.
                if method != "GET" or attempt == 4:
                    raise ExportError(f"Power BI {method} transport failure; details withheld") from None
                self.sleep(min(2 ** attempt, 30))
                continue
            if response.status_code == 401 and not auth_retry:
                auth_retry = True
                continue
            retryable = response.status_code == 429 or (
                method == "GET" and response.status_code in {500, 502, 503, 504}
            )
            if retryable and attempt < 4:
                try:
                    delay = min(max(float(response.headers.get("Retry-After", 2 ** attempt)), 1), 60)
                except ValueError:
                    delay = min(2 ** attempt, 30)
                self.sleep(delay)
                continue
            if not 200 <= response.status_code < 300:
                raise ExportError(f"Power BI {method} returned HTTP {response.status_code}; check access/capacity/run history")
            return response
        raise ExportError("Power BI retry limit reached")

    def pages(self, workspace, report):
        return self.request("GET", f"/groups/{workspace}/reports/{report}/pages").json()["value"]

    def report(self, workspace, report):
        return self.request("GET", f"/groups/{guid(workspace)}/reports/{guid(report)}").json()

    def watermark(self, workspace, dataset, query, column="DataAsOf"):
        result = self.request("POST", f"/groups/{guid(workspace)}/datasets/{guid(dataset)}/executeQueries",
            {"queries": [{"query": query}], "serializerSettings": {"includeNulls": True}}).json()
        results = result.get("results", [])
        if result.get("error") or len(results) != 1 or results[0].get("error"):
            raise ExportError("Freshness query failed; no PNG export attempted")
        tables = results[0].get("tables", [])
        if len(tables) != 1 or tables[0].get("error") or len(tables[0].get("rows", [])) != 1:
            raise ExportError("Freshness query must return exactly one table and one row")
        row = tables[0]["rows"][0]
        if set(row) != {"[" + column + "]"}:
            raise ExportError("Freshness query must return only the configured watermark column")
        return row["[" + column + "]"]

    def export(self, row, timeout_seconds=1200, poll_seconds=10):
        base = f"/groups/{row['workspaceId']}/reports/{row['reportId']}"
        response = self.request("POST", base + "/ExportTo", export_payload(row))
        export_id = quote(str(response.json()["id"]), safe="")
        deadline = self.clock() + timeout_seconds
        while self.clock() < deadline:
            state = self.request("GET", base + "/exports/" + export_id).json()
            if state.get("status") == "Succeeded":
                result = self.request("GET", base + "/exports/" + export_id + "/file")
                if len(result.content) > MAX_IMAGE_BYTES:
                    raise ExportError("Export exceeds the 50 MiB per-image limit")
                return result.content
            if state.get("status") in {"Failed", "Cancelled"}:
                raise ExportError(f"{row['imageName']}: export job failed; inspect Power BI run details")
            if state.get("status") not in {"NotStarted", "Running"}:
                raise ExportError("Unexpected export status")
            remaining = deadline - self.clock()
            if remaining > 0:
                self.sleep(min(poll_seconds, remaining))
        raise ExportError(f"{row['imageName']}: export timed out")


def validate_png(payload):
    """Accept a PNG or a single-PNG ZIP, and verify decoding before publication."""
    if len(payload) > MAX_IMAGE_BYTES:
        raise ExportError("Image payload is too large")
    if payload.startswith(b"PK"):
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            files = [f for f in archive.infolist() if not f.is_dir()]
            if len(files) != 1 or not files[0].filename.lower().endswith(".png"):
                raise ExportError("Expected exactly one PNG in this page export")
            if files[0].file_size > MAX_IMAGE_BYTES:
                raise ExportError("Uncompressed image is too large")
            payload = archive.read(files[0])
    if not payload.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ExportError("The export is not a PNG")
    from PIL import Image
    try:
        with Image.open(io.BytesIO(payload)) as image:
            width, height = image.size
            if image.format != "PNG" or min(width, height) < 1 or width * height > 50_000_000:
                raise ExportError("Unexpected PNG dimensions")
            image.verify()
        with Image.open(io.BytesIO(payload)) as image:
            image.load()
    except ExportError:
        raise
    except Exception as exc:
        raise ExportError("PNG validation failed") from exc
    return payload, {"width": width, "height": height, "bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}


class OneLakeStore:
    def __init__(self, fs, base_uri):
        self.fs, self.base = fs, base_uri.rstrip("/")

    def read_json(self, uri):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "config.json"
            if self.fs.cp(uri, target.as_uri(), False) is False:
                raise ExportError("Could not read OneLake configuration")
            if target.stat().st_size > 4 * 1024 * 1024:
                raise ExportError("Configuration file exceeds 4 MiB")
            return json.loads(target.read_text(encoding="utf-8-sig"))

    def read_optional(self, relative):
        uri = self.base + "/" + relative
        return self.read_json(uri) if self.fs.exists(uri) else None

    def put_json(self, relative, value):
        destination = self.base + "/" + relative
        parent = str(PurePosixPath(relative).parent)
        self.fs.mkdirs(self.base if parent == "." else self.base + "/" + parent)
        if self.fs.put(destination, json.dumps(value, indent=2), True) is False:
            raise ExportError("Could not write OneLake manifest")

    def put_image(self, relative, data):
        parent = str(PurePosixPath(relative).parent)
        self.fs.mkdirs(self.base + "/" + parent)
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "image.png"
            target.write_bytes(data)
            destination = self.base + "/" + relative
            if self.fs.cp(target.as_uri(), destination, False) is False:
                raise ExportError("Could not copy PNG to OneLake")
        # Confirm the server-side byte count; no client mount caching is used.
        files = self.fs.ls(self.base + "/" + parent)
        matches = [f for f in files if f.name.rstrip("/") == PurePosixPath(relative).name]
        if len(matches) != 1 or int(matches[0].size) != len(data):
            raise ExportError("OneLake image size verification failed")


def check_freshness(rows, config, client, *, time_zone="America/Chicago", wait_seconds=0,
                    poll_seconds=30, now=None, sleep=time.sleep, clock=time.monotonic):
    """Read the bound models' data watermarks, never the refresh or export clock."""
    zone = ZoneInfo(time_zone)
    if time_zone != "America/Chicago":
        raise ValueError("This display requires America/Chicago business dates")
    wait_seconds, poll_seconds = int(wait_seconds), int(poll_seconds)
    if not 0 <= wait_seconds <= 3600 or not 1 <= poll_seconds <= 300:
        raise ValueError("Invalid freshness wait/poll settings")
    rules = config.get("freshnessChecks")
    if not isinstance(rules, list) or not rules:
        raise ExportError("Required freshnessChecks configuration is missing; export blocked")
    expected = {(r["workspaceId"], r["reportId"]) for r in rows}
    selected = []
    for workspace, report in sorted(expected):
        matches = [r for r in rules if r.get("reportWorkspaceId") == workspace and r.get("reportId") == report]
        if len(matches) != 1:
            raise ExportError("Each exported report needs exactly one freshness check")
        rule = matches[0]
        bound = client.report(workspace, report)
        if bound.get("datasetId") != guid(rule["datasetId"]):
            raise ExportError("Report model binding differs from the reviewed freshness configuration")
        model_workspace = guid(rule["datasetWorkspaceId"])
        if bound.get("datasetWorkspaceId") and bound["datasetWorkspaceId"] != model_workspace:
            raise ExportError("Report model workspace differs from the freshness configuration")
        watermarks = rule.get("watermarks", [rule])
        if not isinstance(watermarks, list) or not 1 <= len(watermarks) <= 20:
            raise ValueError("A report needs 1–20 reviewed watermarks")
        names = set()
        for index, watermark in enumerate(watermarks):
            if not isinstance(watermark, dict):
                raise ValueError("Each watermark must be an object")
            query = watermark.get("query", "")
            if not isinstance(query, str) or not query.lstrip().upper().startswith("EVALUATE "):
                raise ValueError("Supply a reviewed EVALUATE query returning one data watermark")
            name = str(watermark.get("name", f"watermark-{index+1}"))
            if not name.strip() or name in names:
                raise ValueError("Watermark names must be nonempty and unique within a report")
            names.add(name)
            kind = watermark.get("valueKind", "timestamp")
            if kind not in {"timestamp", "business_date"}:
                raise ValueError("Watermark valueKind must be timestamp or business_date")
            source_zone = ZoneInfo(watermark.get("sourceTimeZone", "UTC"))
            selected.append(({**watermark, "reportId": rule["reportId"],
                "datasetId": rule["datasetId"], "name": name}, model_workspace, source_zone, kind))
    started = clock()
    while True:
        instant = now() if now else datetime.now(timezone.utc)
        if instant.tzinfo is None:
            raise ValueError("Freshness clock must include a timezone")
        today = instant.astimezone(zone).date()
        evidence, stale = [], []
        for rule, workspace, source_zone, kind in selected:
            value = client.watermark(workspace, rule["datasetId"], rule["query"], rule.get("column", "DataAsOf"))
            if not isinstance(value, str) or not value.strip():
                raise ExportError("Data watermark is blank or malformed; export blocked")
            try:
                stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
                if kind == "business_date":
                    data_date = stamp.date()
                    data_as_of = data_date.isoformat()
                    if data_date > today:
                        raise ExportError("Data watermark is future dated; export blocked")
                else:
                    stamp = stamp.replace(tzinfo=source_zone) if stamp.tzinfo is None else stamp
                    if stamp > instant:
                        raise ExportError("Data watermark is future dated; export blocked")
                    data_date = stamp.astimezone(zone).date()
                    data_as_of = stamp.astimezone(zone).isoformat()
            except ValueError:
                raise ExportError("Data watermark is not an ISO date/timestamp") from None
            entry = {"reportId": rule["reportId"], "datasetId": rule["datasetId"], "checkName": rule["name"],
                     "dataAsOfCentral": data_as_of, "dataDateCentral": data_date.isoformat(),
                     "expectedDateCentral": today.isoformat(), "timeZone": time_zone,
                     "checkedAtUtc": instant.isoformat(), "passed": data_date == today}
            evidence.append(entry)
            if not entry["passed"]:
                stale.append(entry)
        if not stale:
            return evidence
        if clock() - started >= wait_seconds:
            raise StaleDataError("Freshness check blocked export: expected " + today.isoformat() +
                              " in America/Chicago; model data dates: " +
                              ", ".join(x["dataDateCentral"] for x in stale))
        sleep(min(poll_seconds, max(0, wait_seconds - (clock() - started))))


def publish_batch(rows, client, store, environment="test", timeout_seconds=1200,
                  poll_seconds=10, pipeline_run_id="", run_id=None, freshness=None,
                  before_publish=None):
    run_id = run_id or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:12]
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", run_id):
        raise ValueError("Invalid run ID")
    prefix = f"runs/{run_id}"
    manifest = {"schemaVersion": 1, "status": "Running", "runId": run_id,
                "environment": environment, "pipelineRunId": pipeline_run_id,
                "exportedAtUtc": datetime.now(timezone.utc).isoformat(), "images": []}
    if freshness is not None:
        manifest["freshness"] = {"beforeExport": freshness}
    try:
        # Download and validate the full set before writing any display images.
        with tempfile.TemporaryDirectory() as directory:
            for index, row in enumerate(rows):
                payload, metadata = validate_png(client.export(row, timeout_seconds, poll_seconds))
                local = Path(directory) / f"{index}.png"
                local.write_bytes(payload)
                manifest["images"].append({
                    "imageName": row["imageName"], "order": row["order"],
                    "duration": row["duration"], "pageId": row["pageId"],
                    "reportId": row["reportId"], "workspaceId": row["workspaceId"],
                    "relativePath": f"{prefix}/images/{row['imageName']}", **metadata,
                })
            if before_publish:
                after = before_publish()
                fields = ("reportId", "datasetId", "checkName", "dataAsOfCentral", "expectedDateCentral")
                signature = lambda entries: [tuple(e.get(k) for k in fields) for e in entries]
                if signature(after) != signature(freshness):
                    raise ExportError("Model data or Central business date changed during export; batch held")
                manifest["freshness"]["beforePublication"] = after
            for index, item in enumerate(manifest["images"]):
                store.put_image(item["relativePath"], (Path(directory) / f"{index}.png").read_bytes())
        manifest["status"] = "Succeeded"
        # Completed immutable runs are the authoritative records. latest.json is
        # only a convenience pointer, not a cross-file transaction or a playlist.
        store.put_json(f"{prefix}/manifest.json", manifest)
        store.put_json(f"{prefix}/_SUCCESS.json", {"status": "Succeeded", "runId": run_id})
        store.put_json("latest.json", {"schemaVersion": 1, "runId": run_id,
                                     "manifestPath": f"{prefix}/manifest.json",
                                     "successPath": f"{prefix}/_SUCCESS.json"})
    except Exception:
        try:
            store.put_json(f"{prefix}/_FAILED.json", {"status": "Failed", "runId": run_id,
                                                      "message": "Export/publication failed; inspect private run history"})
        except Exception:
            pass
        raise
    return manifest


def run_exports(config, client, store, *, mode="validate", upstream_ready=False,
                source_workspace_override="", report_overrides=None, environment="test",
                timeout_seconds=1200, poll_seconds=10, pipeline_run_id="",
                freshness_required=False, freshness_timezone="America/Chicago",
                freshness_wait_seconds=0, freshness_poll_seconds=30,
                freshness_retry_enabled=False, freshness_retry_cutoff="09:00",
                freshness_retry_delay_seconds=900, retry_now=None):
    if mode not in {"validate", "freshness", "export"}:
        raise ValueError("mode must be validate, freshness, or export")
    timeout_seconds, poll_seconds = int(timeout_seconds), int(poll_seconds)
    if not 30 <= timeout_seconds <= 7200 or not 1 <= poll_seconds <= 60:
        raise ValueError("Invalid polling/timeout settings")
    settings = config.get("settings", {})
    if config.get("environment", environment) != environment:
        raise ValueError("The configuration environment does not match this run")
    require_ready = as_bool(config.get("requireUpstreamSuccess", settings.get("waitForIngestion", True)))
    if mode == "export" and require_ready and not as_bool(upstream_ready):
        raise ValueError("Upstream readiness is required. Wire a successful ingestion dependency or confirm readiness for a manual test.")
    retry = None
    if mode == "export" and as_bool(freshness_retry_enabled):
        if not as_bool(freshness_required):
            raise ValueError("Automatic stale-data retries require the freshness guard")
        retry = MorningRetry(store, pipeline_run_id, freshness_retry_cutoff,
                             freshness_retry_delay_seconds, retry_now)
    rows = resolve_pages(normalize_requirements(config, source_workspace_override, report_overrides), client)
    if mode == "validate":
        return {"mode": "validate", "imageCount": len(rows), "images": [
            {k: row[k] for k in ("imageName", "order", "pageId", "pageName")} for row in rows
        ], "note": "Page lookup only; no PNG exports, writes, or data-freshness guarantee"}
    freshness = None
    guard = None
    if as_bool(freshness_required) or mode == "freshness":
        def guard():
            return check_freshness(rows, config, client, time_zone=freshness_timezone,
                wait_seconds=freshness_wait_seconds, poll_seconds=freshness_poll_seconds)
        try:
            freshness = guard()
        except StaleDataError as error:
            if retry:
                retry.stale(error)
            raise
    if mode == "freshness":
        return {"mode": "freshness", "status": "FreshnessVerified", "imageCount": len(rows),
                "freshness": freshness, "imagesExported": False}
    manifest = publish_batch(rows, client, store, environment, timeout_seconds, poll_seconds,
                             pipeline_run_id, freshness=freshness, before_publish=guard)
    if retry:
        retry.completed()
    return {"mode": "export", "runId": manifest["runId"], "imageCount": len(manifest["images"]),
            "manifestPath": f"runs/{manifest['runId']}/manifest.json"}
