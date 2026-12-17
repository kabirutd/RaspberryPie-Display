"""Isolated gallery preparation and Graph upload. No explicit publish or deletion.

Upload/read-back is deliberately not publication acceptance. Live staging requires
an explicit reviewed API contract; the repository defaults never make HTTP calls.
Site Pages uploads can immediately create a published item for existing readers.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlparse
from zoneinfo import ZoneInfo

from image_gallery import render_gallery, validate_batch, DEFAULT_GALLERY_TITLE

CENTRAL = ZoneInfo("America/Chicago")


def parse_image_selection(value):
    """Normalize Fabric null/array values and JSON text, including quoted text.

    Null means all verified manifest images. Invalid or empty selections fail
    rather than silently expanding a requested subset to every image.
    """
    for _ in range(2):
        if not isinstance(value, str):
            break
        try:
            value = json.loads(value)
        except (ValueError, TypeError) as exc:
            raise ValueError('GALLERY_IMAGES_JSON must be null or a JSON image-name array') from exc
    if value is None:
        return None
    if (not isinstance(value, list) or not 1 <= len(value) <= 200
            or any(not isinstance(name, str) or not name for name in value)
            or len({name.lower() for name in value}) != len(value)):
        raise ValueError('GALLERY_IMAGES_JSON must be null or a nonempty unique image-name array')
    return list(value)


def resolve_latest_batch(store, *, business_date, wait_seconds=0, poll_seconds=30,
                         sleep=time.sleep, monotonic=time.monotonic):
    """Freeze the producer's completed pointer once; never list/sort run folders.

    An automatic run needs an export created on its Central business date. This
    does not require source data to have changed; the export owns that decision.
    """
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", business_date):
        raise ValueError("Supply a Central business date")
    if not 0 <= int(wait_seconds) <= 3600 or not 1 <= int(poll_seconds) <= 300:
        raise ValueError("Invalid source wait settings")
    deadline = monotonic() + int(wait_seconds)
    while True:
        pointer = store.read_json("latest.json")
        batch = pointer.get("runId", "")
        if (not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", batch)
                or pointer.get("manifestPath") != f"runs/{batch}/manifest.json"
                or pointer.get("successPath") != f"runs/{batch}/_SUCCESS.json"):
            raise ValueError("Invalid successful-batch pointer")
        manifest = store.read_json(pointer["manifestPath"])
        marker = store.read_json(pointer["successPath"])
        if (all(r.get("runId") == batch and r.get("status") == "Succeeded" for r in (manifest, marker))
                and instant(manifest["exportedAtUtc"]).astimezone(CENTRAL).date().isoformat() == business_date):
            return batch
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise RuntimeError("GALLERY_SOURCE_NOT_READY: no completed export for the Central business date")
        sleep(min(int(poll_seconds), remaining))


def boolean(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in {"true", "false"}:
        return value.strip().lower() == "true"
    raise ValueError("Expected Boolean true/false")


def instant(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("Timestamp must include its timezone")
    return result.astimezone(timezone.utc)


def freshness_label(manifest, allow_warning=False):
    """Consume the export's decision; do not substitute a new today-date rule."""
    decision = manifest.get("freshnessValidation") or {}
    if decision.get("mode") in {"manual_override", "final_stale_fallback"}:
        if not allow_warning:
            raise ValueError("Warning batch needs explicit gallery approval")
        return "Approved export warning: " + decision["mode"]
    evidence = manifest.get("freshness", {})
    for phase in ("beforeExport", "beforePublication"):
        checks = evidence.get(phase)
        if not isinstance(checks, list) or not checks or any(c.get("passed") is not True for c in checks):
            raise ValueError("Missing or failed source evidence: " + phase)
    return "Export freshness checks passed"


def prepare(store, *, batch_id, source_environment, expected_count=6,
            slide_seconds=20, warning_hours=36, allow_warning=False, image_names=None,
            gallery_title=DEFAULT_GALLERY_TITLE, snapshot_profile=None):
    if not batch_id:
        raise ValueError("Supply the exact successful export batch ID")
    manifest, images = validate_batch(store, batch_id=batch_id,
                                     environment=source_environment,
                                     expected_count=int(expected_count))
    label = freshness_label(manifest, boolean(allow_warning))
    if image_names is not None:
        if (not isinstance(image_names, list) or not image_names
                or any(not isinstance(n, str) for n in image_names)
                or len({n.lower() for n in image_names}) != len(image_names)):
            raise ValueError('Gallery selection must contain unique image names')
        by_name = {i['imageName'].lower(): i for i in images}
        if any(n.lower() not in by_name for n in image_names):
            raise ValueError('Selected gallery image is missing from the successful batch')
        images = [by_name[n.lower()] for n in image_names]
    if snapshot_profile is not None:
        from snapshot_profiles import validate_embedded_profile
        snapshot_profile = validate_embedded_profile(snapshot_profile, title=gallery_title)
    render_manifest = {**manifest, 'snapshotProfile': snapshot_profile, "freshness": {**manifest.get("freshness", {}),
        "galleryExportDecision": manifest.get("freshnessValidation"), "galleryStatus": label}}
    page = render_gallery(render_manifest, images, slide_seconds=int(slide_seconds),
                          warning_hours=int(warning_hours), gallery_title=gallery_title)
    payload = page.replace("Private gallery pilot", "Report gallery").replace(
        "This downloaded copy contains the report images.",
        "This page contains a fixed snapshot of the report images.").encode("utf-8")
    # Keep the publication metadata in a separate, immutable checkpoint as well.
    if len(payload) > 9 * 1024 * 1024:
        raise ValueError("Gallery exceeds the conservative 9 MiB HTML budget")
    stamp = instant(manifest["exportedAtUtc"])
    central = stamp.astimezone(CENTRAL)
    digest = hashlib.sha256(payload).hexdigest()
    name = f"power-bi-{central:%Y-%m-%d-%H%M%S}-{batch_id}-{digest[:12]}.html"
    if snapshot_profile is not None and snapshot_profile['schemaVersion'] == 2:
        from gallery_filenames import archive_filename
        name = archive_filename(dict(batchId=batch_id, htmlSha256=digest,
                                    exportedAtUtc=stamp.isoformat(),
                                    galleryTitle=gallery_title.strip(),
                                    snapshotProfile=snapshot_profile))
    return payload, dict(schemaVersion=1, status="Prepared", batchId=batch_id,
                        exportedAtUtc=stamp.isoformat(), dateCentral=central.date().isoformat(),
                        generatedCentral=central.isoformat(), sourceEnvironment=source_environment,
                        imageCount=len(images), galleryTitle=gallery_title.strip(), snapshotProfile=snapshot_profile,
                        htmlSha256=digest, htmlBytes=len(payload),
                        filename=name, freshnessStatus=label,
                        freshnessValidation=manifest.get("freshnessValidation"),
                        freshness=manifest.get("freshness", {}))


def validate_target(config):
    if config.get("environment") not in {"dev", "prod"}:
        raise ValueError("Explicit dev/prod environment required")
    for key in ("siteUrl", "driveId", "parentItemId"):
        if not isinstance(config.get(key), str) or not config[key] or "__" in config[key]:
            raise ValueError("Missing approved target mapping: " + key)
    url = urlparse(config["siteUrl"])
    if (url.scheme != "https" or url.hostname != "vinsonprocess.sharepoint.com" or
            url.username or url.query or url.fragment or not url.path.startswith("/sites/")):
        raise ValueError("Only the approved work SharePoint tenant is allowed")
    # Compare the complete identity tuple, not display names or inferred replacements.
    expected = config.get("approvedTargets", {}).get(config["environment"])
    actual = {k: config[k] for k in ("siteUrl", "driveId", "parentItemId")}
    if actual != expected:
        raise ValueError("Destination differs from the reviewed environment mapping")
    if config["environment"] == "prod":
        dev = config.get("approvedTargets", {}).get("dev", {})
        if actual == dev or (dev.get("driveId"), dev.get("parentItemId")) == (actual["driveId"], actual["parentItemId"]):
            raise ValueError("Production cannot reuse the dev staging folder")
    return actual


class GraphStage:
    """Immutable upload sessions with fail-on-collision and hash reconciliation.

    token_provider returns an approved Graph token in memory. No token, upload URL,
    response body, or credential is written to checkpoints or errors.
    """

    def __init__(self, config, token_provider, *, session=None, sleep=time.sleep):
        self.target = validate_target(config)
        if not boolean(config.get("apiContractReviewed", False)):
            raise ValueError("Live API staging contract has not been reviewed")
        if session is None:
            import requests
            session = requests.Session()
        self.session, self.token_provider, self.sleep = session, token_provider, sleep
        self.base = "https://graph.microsoft.com/v1.0"
        self.drive = quote(self.target["driveId"], safe="")
        self.parent = quote(self.target["parentItemId"], safe="")

    def request(self, method, path, **kwargs):
        # Only idempotent reads are retried here; mutation ambiguity is reconciled.
        retries = 3 if method == "GET" else 0
        for attempt in range(retries + 1):
            response = self.session.request(method, self.base + path,
                headers={"Authorization": "Bearer " + self.token_provider()},
                timeout=60, allow_redirects=False, **kwargs)
            if response.status_code in {429, 500, 502, 503, 504} and attempt < retries:
                try:
                    delay = float(response.headers.get("Retry-After", 2 ** attempt))
                except ValueError:
                    delay = 2 ** attempt
                self.sleep(min(30, max(1, delay)))
                continue
            return response

    def path(self, name):
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,240}\.html", name):
            raise ValueError("Unsafe gallery filename")
        return f"/drives/{self.drive}/items/{self.parent}:/{quote(name, safe='') }"

    def lookup(self, name):
        response = self.request("GET", self.path(name))
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise RuntimeError(f"Graph lookup failed (HTTP {response.status_code})")
        return response.json()

    def readback(self, item):
        item_id = quote(item["id"], safe="")
        response = self.request("GET", f"/drives/{self.drive}/items/{item_id}/content")
        if response.status_code == 302:
            url = response.headers.get("Location", "")
            parsed = urlparse(url)
            # Download capabilities are received from Graph; never forward bearer tokens.
            if parsed.scheme != "https" or not parsed.hostname or not (
                    parsed.hostname.endswith(".sharepoint.com") or parsed.hostname.endswith(".1drv.com")):
                raise RuntimeError("Unexpected Graph download host")
            response = self.session.request("GET", url, timeout=60, allow_redirects=False)
        if response.status_code != 200:
            raise RuntimeError(f"Read-back failed (HTTP {response.status_code})")
        return response.content

    def verified(self, item, metadata):
        if hashlib.sha256(self.readback(item)).hexdigest() != metadata["htmlSha256"]:
            raise RuntimeError("SharePoint content hash mismatch; last-good untouched")
        url = urlparse(item.get("webUrl", ""))
        site = urlparse(self.target["siteUrl"])
        if url.scheme != "https" or url.hostname != site.hostname or not url.path.lower().startswith(site.path.lower().rstrip("/") + "/"):
            raise RuntimeError("Returned page URL is outside the approved site")
        return {**metadata, "status": "StagedAwaitingPageAcceptance", "itemId": item["id"],
                "webUrl": item["webUrl"], "etag": item.get("eTag"),
                "observedPublication": item.get("publication"),
                "publicationAccepted": False, "latestChanged": False}

    def stage(self, payload, metadata):
        name = metadata["filename"]
        existing = self.lookup(name)
        if existing:
            return self.verified(existing, metadata)
        # Sessions supply documented conflictBehavior=fail rather than implicit PUT overwrite.
        response = self.request("POST", self.path(name) + ":/createUploadSession",
                                json={"item": {"@microsoft.graph.conflictBehavior": "fail", "name": name}})
        if response.status_code not in {200, 201}:
            raise RuntimeError(f"Upload session failed (HTTP {response.status_code})")
        upload_url = response.json()["uploadUrl"]
        parsed = urlparse(upload_url)
        if parsed.scheme != "https" or not parsed.hostname or not (
                parsed.hostname.endswith(".sharepoint.com") or parsed.hostname.endswith(".1drv.com")):
            raise RuntimeError("Unexpected upload-session host")
        chunk_size = 10 * 320 * 1024
        for offset in range(0, len(payload), chunk_size):
            chunk = payload[offset:offset + chunk_size]
            try:
                result = self.session.request("PUT", upload_url, data=chunk, timeout=60,
                    allow_redirects=False, headers={"Content-Length": str(len(chunk)),
                    "Content-Range": f"bytes {offset}-{offset + len(chunk) - 1}/{len(payload)}"})
            except Exception:
                # Never repeat an ambiguous final mutation blindly.
                item = self.lookup(name)
                if item:
                    return self.verified(item, metadata)
                raise RuntimeError("Upload outcome unresolved; reconcile the same filename before rerun") from None
            if result.status_code not in {200, 201, 202}:
                item = self.lookup(name)
                if item:
                    return self.verified(item, metadata)
                raise RuntimeError(f"Upload failed (HTTP {result.status_code}); no latest switch")
        item = self.lookup(name)
        if not item:
            raise RuntimeError("Completed upload is not visible; reconciliation required")
        return self.verified(item, metadata)


def retention_preview(records, *, now=None, retention_days=30, protected=()):
    """Preview only. No deletion client exists in this implementation."""
    if not 2 <= int(retention_days) <= 3650:
        raise ValueError("Invalid retention days")
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=int(retention_days))
    good = sorted((r for r in records if r.get("status") == "Accepted"),
                  key=lambda r: instant(r["exportedAtUtc"]), reverse=True)
    keep = set(protected) | {r["batchId"] for r in good[:2]}
    result = []
    for record in records:
        if (record.get("status") == "Accepted" and record.get("ownedByGallery") is True
                and record["batchId"] not in keep and not record.get("shared")
                and not record.get("recoveryRequired") and not record.get("active")
                and instant(record["exportedAtUtc"]) < cutoff):
            result.append({"batchId": record["batchId"], "itemId": record.get("itemId"),
                           "action": "PreviewOnly"})
    return result
