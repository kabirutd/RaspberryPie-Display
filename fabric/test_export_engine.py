import copy
import io
import json
import unittest
import uuid
import zipfile

from PIL import Image

from export_engine import (
    ExportError, PowerBIClient, as_bool, export_payload, lake_path,
    normalize_requirements, publish_batch, report_link, resolve_pages,
    run_exports, validate_png,
)

W, R, W2, R2 = [str(uuid.UUID(int=n)) for n in range(1, 5)]


def png():
    buffer = io.BytesIO()
    Image.new("RGB", (20, 10), "navy").save(buffer, format="PNG")
    return buffer.getvalue()


def requirements():
    return {"documentType": "warehouse-report-image-requirements", "schemaVersion": 1,
            "settings": {"waitForIngestion": "Yes"}, "images": [
                {"enabled": "Yes", "order": "1", "duration": "10", "imageName": "one.png",
                 "reportUrl": f"https://app.fabric.microsoft.com/groups/{W}/reports/{R}/page1?experience=fabric-developer",
                 "pageName": "", "filters": ""},
                {"enabled": "Yes", "order": "2", "duration": "10", "imageName": "two.png",
                 "reportUrl": f"https://app.powerbi.com/groups/{W}/reports/{R}/page2", "filters": ""},
            ]}


class FakeClient:
    def __init__(self, fail_on=0):
        self.calls, self.exports, self.fail_on = 0, 0, fail_on

    def pages(self, *args):
        self.calls += 1
        return [{"name": "page1", "displayName": "Overview"},
                {"name": "page2", "displayName": "Trends"}]

    def export(self, *args):
        self.exports += 1
        if self.exports == self.fail_on:
            raise ExportError("Simulated render failure")
        return png()


class FakeStore:
    def __init__(self, fail_image=0):
        self.jsons = {"latest.json": {"runId": "previous-good-run"}}
        self.images, self.fail_image = {}, fail_image

    def put_image(self, key, payload):
        if len(self.images) + 1 == self.fail_image:
            raise ExportError("Simulated storage failure")
        self.images[key] = payload

    def put_json(self, key, value):
        self.jsons[key] = copy.deepcopy(value)


class Response:
    def __init__(self, status=200, data=None, content=b"", headers=None):
        self.status_code, self.data, self.content, self.headers = status, data, content, headers or {}

    def json(self):
        return self.data


class Session:
    def __init__(self, *responses):
        self.responses, self.calls = list(responses), []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class ExportTests(unittest.TestCase):
    def test_extracts_page_from_fabric_url(self):
        rows = normalize_requirements(requirements())
        self.assertEqual([r["pageId"] for r in rows], ["page1", "page2"])

    def test_duplicate_names_rejected_case_insensitive(self):
        data = requirements()
        data["images"][1]["imageName"] = "ONE.PNG"
        with self.assertRaises(ValueError):
            normalize_requirements(data)

    def test_path_traversal_and_bad_extensions_rejected(self):
        for name in ["../one.png", "dir/one.png", "one.jpg"]:
            data = requirements()
            data["images"][0]["imageName"] = name
            with self.assertRaises(ValueError):
                normalize_requirements(data)

    def test_disabled_image_omitted(self):
        data = requirements()
        data["images"][1]["enabled"] = "No"
        self.assertEqual(len(normalize_requirements(data)), 1)

    def test_free_text_and_url_filters_not_silently_ignored(self):
        data = requirements()
        data["images"][0]["filters"] = "Dallas only"
        with self.assertRaises(ValueError):
            normalize_requirements(data)
        with self.assertRaises(ValueError):
            report_link(requirements()["images"][0]["reportUrl"] + "&filter=Site eq 1")

    def test_unsupported_or_empty_inputs_fail_closed(self):
        for change in [{"images": []}, {"schemaVersion": 99}, {"documentType": "other"}]:
            with self.assertRaises(ValueError):
                normalize_requirements({**requirements(), **change})
        with self.assertRaises(ValueError):
            as_bool("probably")

    def test_workspace_and_report_override(self):
        row = normalize_requirements(requirements(), W2, {R: R2})[0]
        self.assertEqual((row["workspaceId"], row["reportId"]), (W2, R2))

    def test_page_lookup_cached_per_report(self):
        client = FakeClient()
        rows = resolve_pages(normalize_requirements(requirements()), client)
        self.assertEqual(client.calls, 1)
        self.assertEqual(rows[0]["pageName"], "Overview")

    def test_missing_or_mismatched_page_rejected(self):
        data = requirements()
        data["images"][0]["pageName"] = "Wrong title"
        with self.assertRaises(ExportError):
            resolve_pages(normalize_requirements(data), FakeClient())
        data["images"][0]["pageName"] = ""
        data["images"][0]["pageId"] = "missing-page"
        with self.assertRaises(ExportError):
            resolve_pages(normalize_requirements(data), FakeClient())

    def test_visible_name_lookup_requires_unique_match(self):
        data = requirements()
        data["images"][0]["reportUrl"] = f"https://app.powerbi.com/groups/{W}/reports/{R}"
        data["images"][0]["pageName"] = "Overview"
        self.assertEqual(resolve_pages(normalize_requirements(data), FakeClient())[0]["pageId"], "page1")

    def test_payload_uses_one_page_filters_and_bookmark(self):
        row = normalize_requirements(requirements())[0]
        row.update(exportFilters=["Sites/Name eq 'Dallas'"], bookmark={"name": "DisplayView"})
        payload = export_payload(row)["powerBIReportConfiguration"]
        self.assertEqual(payload["pages"], [{"pageName": "page1", "bookmark": {"name": "DisplayView"}}])
        self.assertEqual(payload["reportLevelFilters"], [{"filter": "Sites/Name eq 'Dallas'"}])

    def test_validate_mode_has_no_exports_or_writes(self):
        client, store = FakeClient(), FakeStore()
        result = run_exports(requirements(), client, store)
        self.assertEqual(result["imageCount"], 2)
        self.assertEqual(client.exports, 0)
        self.assertEqual(store.images, {})
        self.assertEqual(store.jsons["latest.json"]["runId"], "previous-good-run")

    def test_export_requires_upstream_attestation(self):
        client = FakeClient()
        with self.assertRaises(ValueError):
            run_exports(requirements(), client, FakeStore(), mode="export")
        self.assertEqual(client.calls, 0)

    def test_no_wait_config_exports_without_upstream_attestation(self):
        data = requirements()
        data["settings"]["waitForIngestion"] = "No"
        result = run_exports(data, FakeClient(), FakeStore(), mode="export")
        self.assertEqual(result["imageCount"], 2)

    def test_environment_mismatch_rejected(self):
        data = {**requirements(), "environment": "test"}
        with self.assertRaises(ValueError):
            run_exports(data, FakeClient(), FakeStore(), environment="prod")

    def test_png_decodes_and_metadata_is_present(self):
        raw, metadata = validate_png(png())
        self.assertEqual(metadata["width"], 20)
        self.assertEqual(metadata["height"], 10)
        self.assertEqual(len(metadata["sha256"]), 64)
        with self.assertRaises(ExportError):
            validate_png(b"<html>login</html>")
        with self.assertRaises(ExportError):
            validate_png(png()[:30])

    def test_single_png_zip_is_supported_without_extracting_paths(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("../page.png", png())
        self.assertEqual(validate_png(buffer.getvalue())[0], png())
        with zipfile.ZipFile(buffer, "a") as archive:
            archive.writestr("other.png", png())
        with self.assertRaises(ExportError):
            validate_png(buffer.getvalue())

    def test_export_failure_keeps_last_good_pointer_and_no_images(self):
        store = FakeStore()
        with self.assertRaises(ExportError):
            publish_batch(normalize_requirements(requirements()), FakeClient(fail_on=2), store, run_id="failed")
        self.assertEqual(store.images, {})
        self.assertEqual(store.jsons["latest.json"]["runId"], "previous-good-run")
        self.assertIn("runs/failed/_FAILED.json", store.jsons)

    def test_partial_storage_failure_does_not_publish_batch(self):
        store = FakeStore(fail_image=2)
        with self.assertRaises(ExportError):
            publish_batch(normalize_requirements(requirements()), FakeClient(), store, run_id="partial")
        self.assertEqual(store.jsons["latest.json"]["runId"], "previous-good-run")
        self.assertNotIn("runs/partial/_SUCCESS.json", store.jsons)

    def test_success_manifest_and_complete_marker_precede_latest(self):
        store = FakeStore()
        publish_batch(normalize_requirements(requirements()), FakeClient(), store, run_id="complete")
        self.assertEqual(len(store.images), 2)
        self.assertEqual(store.jsons["latest.json"]["runId"], "complete")
        self.assertIn("runs/complete/_SUCCESS.json", store.jsons)
        self.assertEqual(store.jsons["runs/complete/manifest.json"]["status"], "Succeeded")

    def test_polling_uses_official_file_endpoint(self):
        session = Session(Response(202, {"id": "job/one"}), Response(200, {"status": "Running"}),
                          Response(200, {"status": "Succeeded"}), Response(content=png()))
        client = PowerBIClient(lambda: "not-a-real-token", session, sleep=lambda _: None)
        self.assertEqual(client.export(normalize_requirements(requirements())[0]), png())
        self.assertTrue(session.calls[-1][1].endswith("/exports/job%2Fone/file"))
        self.assertFalse(session.calls[-1][2]["allow_redirects"])

    def test_retry_get_and_429_but_not_ambiguous_export_timeout(self):
        sleeps = []
        session = Session(Response(429, headers={"Retry-After": "3"}), Response(200, {"value": []}))
        PowerBIClient(lambda: "fake", session, sleep=sleeps.append).pages(W, R)
        self.assertEqual(sleeps, [3])
        session = Session(TimeoutError("lost response"))
        with self.assertRaises(ExportError):
            PowerBIClient(lambda: "fake", session).export(normalize_requirements(requirements())[0])
        self.assertEqual(len(session.calls), 1)

    def test_poll_timeout_and_failed_status(self):
        session = Session(Response(202, {"id": "job"}), Response(200, {"status": "Failed"}))
        with self.assertRaises(ExportError):
            PowerBIClient(lambda: "fake", session).export(normalize_requirements(requirements())[0])
        ticks = iter([0, 2000])
        session = Session(Response(202, {"id": "job"}))
        with self.assertRaises(ExportError):
            PowerBIClient(lambda: "fake", session, clock=lambda: next(ticks)).export(normalize_requirements(requirements())[0])

    def test_lake_path_uses_both_guids_and_files_path(self):
        self.assertIn(f"{W}@onelake.dfs.fabric.microsoft.com/{R}/Files/TV-Display", lake_path(W, R, "Files/TV-Display"))
        for bad in ["Files/../Tables", "Tables/x", "Files\\x", "Files/%2e%2e/x", "Files/x?query"]:
            with self.assertRaises(ValueError):
                lake_path(W, R, bad)


if __name__ == "__main__":
    unittest.main()
