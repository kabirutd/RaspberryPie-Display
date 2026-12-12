"""Offline failure and contract tests. No credentials, HTTP, or cloud writes."""
import copy
import hashlib
import io
import json
import unittest
from datetime import datetime, timezone

from PIL import Image
from build_sharepoint_gallery import DEFAULTS, RUNTIME, notebook, pipeline
from sharepoint_gallery import GraphStage, boolean, prepare, retention_preview, validate_target, resolve_latest_batch


class Store:
    def __init__(self):
        stream = io.BytesIO()
        Image.new("RGB", (8, 6), "navy").save(stream, format="PNG")
        self.png = stream.getvalue()
        self.manifest = dict(runId="batch-test", status="Succeeded", environment="prod",
            exportedAtUtc="2026-01-02T02:30:00+00:00", freshness={
                "beforeExport": [dict(passed=True)], "beforePublication": [dict(passed=True)]},
            images=[dict(imageName=f"report-{i}.png", order=i, relativePath=f"runs/batch-test/images/report-{i}.png",
                bytes=len(self.png), sha256=hashlib.sha256(self.png).hexdigest(), width=8, height=6) for i in range(6)])

    def read_json(self, path):
        return self.manifest if path.endswith("manifest.json") else dict(runId="batch-test", status="Succeeded")

    def read_bytes(self, path):
        return self.png


def config():
    target = dict(siteUrl="https://vinsonprocess.sharepoint.com/sites/Pilot", driveId="drive", parentItemId="dev-folder")
    return dict(environment="dev", apiContractReviewed=True, approvedTargets={"dev": target}, **target)


class Response:
    def __init__(self, status, data=None, content=b"", headers=None):
        self.status_code, self.data, self.content, self.headers = status, data, content, headers or {}

    def json(self):
        return self.data


class Session:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class GalleryTests(unittest.TestCase):
    def resolver_store(self, exported='2026-01-02T02:30:00+00:00'):
        store = Store()
        store.manifest['exportedAtUtc'] = exported
        original = store.read_json
        store.read_json = lambda path: dict(runId='batch-test', manifestPath='runs/batch-test/manifest.json',
            successPath='runs/batch-test/_SUCCESS.json') if path == 'latest.json' else original(path)
        return store

    def test_automatic_resolution_uses_central_export_date(self):
        store = self.resolver_store()
        self.assertEqual(resolve_latest_batch(store, business_date='2026-01-01'), 'batch-test')
        with self.assertRaisesRegex(RuntimeError, 'SOURCE_NOT_READY'):
            resolve_latest_batch(store, business_date='2026-01-02')

    def test_automatic_resolution_waits_with_a_bound(self):
        store = self.resolver_store()
        clock = [0]
        def sleep(seconds): clock[0] += seconds
        with self.assertRaisesRegex(RuntimeError, 'SOURCE_NOT_READY'):
            resolve_latest_batch(store, business_date='2026-01-02', wait_seconds=60, poll_seconds=30,
                                 sleep=sleep, monotonic=lambda: clock[0])
        self.assertEqual(clock[0], 60)

    def test_automatic_resolution_rejects_escaping_pointer(self):
        store = self.resolver_store()
        store.read_json = lambda path: dict(runId='../other', manifestPath='../other', successPath='../other')
        with self.assertRaises(ValueError): resolve_latest_batch(store, business_date='2026-01-02')

    def test_six_images_and_central_archive_date(self):
        payload, result = prepare(Store(), batch_id="batch-test", source_environment="prod")
        self.assertEqual(result["imageCount"], 6)
        self.assertEqual(result["dateCentral"], "2026-01-01")
        self.assertIn("-06:00", result["generatedCentral"])
        self.assertIn(b"data:image/png;base64,", payload)
        self.assertEqual(result, prepare(Store(), batch_id="batch-test", source_environment="prod")[1])

    def test_daylight_saving_and_unique_rerun_content(self):
        store = Store()
        store.manifest["exportedAtUtc"] = "2026-07-02T02:30:00+00:00"
        _, result = prepare(store, batch_id="batch-test", source_environment="prod")
        self.assertIn("-05:00", result["generatedCentral"])
        _, changed = prepare(store, batch_id="batch-test", source_environment="prod", slide_seconds=30)
        self.assertNotEqual(result["filename"], changed["filename"])

    def test_missing_exact_batch_or_evidence_blocks(self):
        for batch, freshness in (("", {}), ("batch-test", {}),
                                  ("batch-test", {"beforeExport": [dict(passed=True)]})):
            store = Store()
            store.manifest["freshness"] = freshness
            with self.assertRaises(ValueError):
                prepare(store, batch_id=batch, source_environment="prod")

    def test_warning_batch_requires_flag_and_remains_visible(self):
        for mode in ("manual_override", "final_stale_fallback"):
            store = Store()
            store.manifest["freshnessValidation"] = dict(mode=mode, reason="Reviewed export")
            with self.assertRaises(ValueError):
                prepare(store, batch_id="batch-test", source_environment="prod")
            payload, result = prepare(store, batch_id="batch-test", source_environment="prod", allow_warning=True)
            self.assertIn(mode.encode(), payload)
            self.assertIn("warning", result["freshnessStatus"])

    def test_hash_corruption_blocks(self):
        store = Store()
        store.png += b"corrupt"
        with self.assertRaises(ValueError):
            prepare(store, batch_id="batch-test", source_environment="prod")

    def test_count_and_environment_block(self):
        for environment, count in (("dev", 6), ("prod", 4)):
            with self.assertRaises(ValueError):
                prepare(Store(), batch_id="batch-test", source_environment=environment, expected_count=count)

    def test_boolean_and_parameter_types(self):
        self.assertTrue(boolean(" TRUE "))
        self.assertFalse(boolean("False"))
        with self.assertRaises(ValueError):
            boolean([])
        definition = pipeline()["properties"]
        nb_params = definition["activities"][0]["typeProperties"]["parameters"]
        self.assertEqual(nb_params["TARGET_CONFIG_JSON"]["type"], "string")
        self.assertEqual(nb_params["DRY_RUN"]["type"], "bool")
        self.assertTrue(definition["parameters"]["DRY_RUN"]["defaultValue"])
        self.assertFalse(DEFAULTS["WRITE_OUTPUT"])
        self.assertNotIn("schedule", definition)
        self.assertEqual(definition["activities"][1]["typeProperties"]["parameters"].keys(), {"ToEmail", "Subject", "HtmlBody"})
        for cell in notebook()["cells"]:
            if cell["cell_type"] == "code":
                compile("".join(cell["source"]), "notebook-cell", "exec")
        compile(RUNTIME, "runtime", "exec")

    def test_target_validation_and_contract_gate(self):
        for key, value in (("siteUrl", "https://evil.example/sites/Pilot"), ("parentItemId", "other")):
            cfg = config()
            cfg[key] = value
            with self.assertRaises(ValueError):
                validate_target(cfg)
        cfg = config()
        cfg["environment"] = "prod"
        cfg["approvedTargets"]["prod"] = cfg["approvedTargets"]["dev"]
        with self.assertRaises(ValueError):
            validate_target(cfg)
        cfg = config()
        cfg["apiContractReviewed"] = False
        with self.assertRaises(ValueError):
            GraphStage(cfg, lambda: "unused")

    def test_existing_upload_is_reconciled_not_replaced(self):
        payload, metadata = prepare(Store(), batch_id="batch-test", source_environment="prod")
        item = dict(id="item", webUrl="https://vinsonprocess.sharepoint.com/sites/Pilot/SitePages/test.html")
        session = Session([Response(200, item), Response(200, content=payload)])
        result = GraphStage(config(), lambda: "TEST-TOKEN", session=session).stage(payload, metadata)
        self.assertEqual(result["status"], "StagedAwaitingPageAcceptance")
        self.assertFalse(result["publicationAccepted"])
        self.assertFalse(result["latestChanged"])
        self.assertTrue(all(call[0] == "GET" for call in session.calls))

    def test_collision_hash_mismatch_keeps_last_good(self):
        payload, metadata = prepare(Store(), batch_id="batch-test", source_environment="prod")
        session = Session([Response(200, dict(id="item")), Response(200, content=b"wrong")])
        with self.assertRaisesRegex(RuntimeError, "hash mismatch"):
            GraphStage(config(), lambda: "TEST", session=session).stage(payload, metadata)
        self.assertTrue(all(call[0] == "GET" for call in session.calls))

    def test_upload_session_fail_on_conflict_and_no_bearer_on_capability(self):
        payload, metadata = prepare(Store(), batch_id="batch-test", source_environment="prod")
        item = dict(id="item", webUrl="https://vinsonprocess.sharepoint.com/sites/Pilot/SitePages/test.html")
        session = Session([Response(404), Response(200, dict(uploadUrl="https://vinsonprocess.sharepoint.com/upload")),
                           Response(201, item), Response(200, item), Response(200, content=payload)])
        result = GraphStage(config(), lambda: "TEST", session=session).stage(payload, metadata)
        self.assertEqual(session.calls[1][2]["json"]["item"]["@microsoft.graph.conflictBehavior"], "fail")
        self.assertNotIn("Authorization", session.calls[2][2]["headers"])
        self.assertFalse(result["latestChanged"])

    def test_ambiguous_upload_reconciles_without_repeated_put(self):
        payload, metadata = prepare(Store(), batch_id="batch-test", source_environment="prod")
        item = dict(id="item", webUrl="https://vinsonprocess.sharepoint.com/sites/Pilot/SitePages/test.html")
        session = Session([Response(404), Response(200, dict(uploadUrl="https://vinsonprocess.sharepoint.com/upload")),
                           TimeoutError("sensitive error omitted"), Response(200, item), Response(200, content=payload)])
        GraphStage(config(), lambda: "TEST", session=session).stage(payload, metadata)
        self.assertEqual(sum(call[0] == "PUT" for call in session.calls), 1)

    def test_bounded_read_retries(self):
        delays = []
        session = Session([Response(429, headers={"Retry-After": "999"})] * 4)
        with self.assertRaisesRegex(RuntimeError, "HTTP 429"):
            GraphStage(config(), lambda: "TEST", session=session, sleep=delays.append).lookup("test.html")
        self.assertEqual(delays, [30, 30, 30])

    def test_retention_protects_shared_active_last_two_and_recovery(self):
        rows = [dict(batchId=str(i), exportedAtUtc=f"2025-01-{i+1:02}T00:00:00+00:00",
                     status="Accepted", ownedByGallery=True) for i in range(8)]
        rows[0]["shared"] = True
        rows[1]["active"] = True
        rows[2]["recoveryRequired"] = True
        rows[3]["ownedByGallery"] = False
        result = retention_preview(rows, protected=["4"], now=datetime(2026, 1, 1, tzinfo=timezone.utc))
        self.assertEqual([r["batchId"] for r in result], ["5"])
        self.assertEqual(result[0]["action"], "PreviewOnly")


if __name__ == "__main__":
    unittest.main()
