# Exporting pages and proving freshness

> Public edition. Target names, account values and recipient labels are examples. Use the approved configuration for actual values and activity names.

[Runbook](12_TV_Display_PiSignage_API_Runbook.md) · [Operating procedures](operations-and-troubleshooting.md)

This module describes the checked-in [export engine](../../fabric/export_engine.py) and [notebook wrapper](../../fabric/build_bundle.py). The current OneLake report lists and installed runtime are **[NOT VERIFIED]**.

## Identify the report and page

1. The wrapper resolves configuration and output independently with workspace and lakehouse GUIDs. The [environment mapping](parameters-and-environment-mappings.md) shows the reviewed paths. Check both pairs before running. Delivery resolves the configuration path against the output lakehouse.
2. `normalize_requirements` (lines 181–255) accepts schemaVersion 1 and either documentType listed in that function, including `warehouse-report-image-requirements`. The images array holds 1–200 entries. Use Boolean enabled flags, case-insensitively unique safe names ending in lowercase .png, nonnegative integer order and positive duration. Delivery checks enabled rows independently, so avoid string flags. Export sorts by order and then lowercase image name.
3. A report URL can supply IDs. An explicit workspace override takes precedence over the row workspace. The overrides object can then replace the report or both IDs. Verify corresponding freshness bindings and delivery configuration too.
4. `resolve_pages` caches the page list per workspace/report. An internal page ID must match exactly once. Without it, the visible name must be unique. Supplying both checks for renames. Keep a page's saved filters, bookmark and report-level export filter distinct. A free-text filter is rejected. The engine accepts at most one API filter expression and an optional bookmark with either name or state.

## Power BI calls

`PowerBIClient` (lines 292–414) uses the base https://api.powerbi.com/v1.0/myorg and a token provider. Paths below start under `/groups/{workspace}`. Model calls use the bound dataset workspace. Report calls use the report workspace.

| Method and suffix | Request and expected response |
|---|---|
| GET `/reports/{report}/pages` | Match name and displayName in value |
| GET `/reports/{report}` | Match datasetId and available datasetWorkspaceId against the rule or exemption |
| POST `/datasets/{dataset}/refreshes` | Optional NoNotification refresh. Extract a GUID from Location, RequestId or x-ms-request-id |
| GET `/datasets/{dataset}/refreshes?$top=10` | Match the accepted requestId uniquely and await Completed. Unknown, InProgress and NotStarted continue polling |
| POST `/datasets/{dataset}/executeQueries` | One DAX query with includeNulls true. Expect one error-free result and table. A watermark needs one row and only the specified column, normally [DataAsOf] |
| POST `/reports/{report}/ExportTo` | One request per page. Save the returned export id |
| GET `/reports/{report}/exports/{id}` | Poll NotStarted or Running. Succeeded permits download. Failed, Cancelled, unexpected state or timeout stops the batch |
| GET `/reports/{report}/exports/{id}/file` | Download and validate the content |

Minimal payload from `export_payload` (lines 280–290), with an illustrative placeholder.

```json
{"format":"PNG","powerBIReportConfiguration":{"pages":[{"pageName":"<internal-page-id>"}]}}
```

Optional bookmark attaches to the page. reportLevelFilters and identities attach to powerBIReportConfiguration. Keep real identities private. Default polling is 10 seconds with a 1,200-second deadline per refresh or export. Individual calls default to 60 seconds without redirects. Up to five request attempts allow one 401 retry, 429 backoff using numeric Retry-After bounded to 1–60 seconds, and GET retries for transport errors and 500/502/503/504. A transport failure on a POST stops processing because the server may have accepted it.

## What the date checks prove

The [Warehouse release](../warehouse-freshness-recovery.html) records the current-published inventory snapshot using Inventory Snapshot UTC on both Warehouse pages. It made OTD work-order and EPS source dates advisory. It does not establish today's deployed DAX. In the code, each exported report needs exactly one rule or an explicit, explained exemption tied to its model. At least one blocking check must remain. A refreshed model can expose the latest published batch even when that batch is old.

- `run_exports` (724 onward) resolves pages first. Optional model refresh verifies bindings and refreshes each distinct declared model once per attempt. The upstream-ready gate, if configured, still applies during recovery.
- `check_freshness` (560–666) accepts 1–20 named watermarks per rule. Queries begin with EVALUATE. Timestamp values use their zone or sourceTimeZone, default UTC. Convert to America/Chicago with daylight saving. A business_date retains the supplied date. Reject blank, invalid or future values. Enforce the Central day for regular checks.
- `verify_source_snapshot` (485–557) handles optional unchanged CDC sources such as the historical Smartsheet case. Require a same-day canonical run PASS and a PASS publication receipt with valid timestamps, matching reviewed sheet sets and versions, and matching model SheetId, Version and BatchId tuples. Re-read both receipts to detect changes. The publication can be older if its versions still match. A missing check, failed publication or unpublished change cannot count as verified unchanged. The strict controller additionally requires the actual data date to equal today. Current use of this optional rule is **[NOT VERIFIED]**.
- Check beforeExport, render the full batch to temporary storage, then check beforePublication. Compare report, dataset, check name, Central watermark, expected date and source evidence. A change during rendering holds the batch. A successful decode alone cannot prove the correct filters or chart content. Compare both Warehouse headers with the evidence and inspect each expected page.

## Retry and override decisions

Source anchors include `MorningRetry` (39–97), `validate_stale_dates` (110–122), `run_exports`, [pipeline policy](../../fabric/pipeline-content.template.json) and [delivery validation](../../fabric/pisignage_deploy.py) lines 88–178.

| Condition | Behavior |
|---|---|
| Late watermark before export | Default in-attempt wait up to 600 seconds, polling every 30 seconds. If still stale, the retry helper writes Stale and raises StaleDataError with TV_DISPLAY_STALE_RETRYABLE: only when eligible |
| Another attempt | Same Central business day, fewer than four attempts, and now plus 900 seconds strictly before 09:00. Fabric policy allows three retries. The helper records state across sessions. Changing its delay alone does not change the pipeline interval |
| Cutoff | A decision at 08:45 with a 15-minute delay cannot schedule another eligible retry. The cutoff governs retries, not the completion time of a running export. A first manual strict check after 09:00 can still succeed with current data |
| Terminal fallback explicitly enabled | Requires bounded retries and terminal evidence. On a stale decision with no eligible retry, the engine checks every dated observation against the configured 0–2 Central calendar days and records PublishedWithStaleData. The delivery notebook checks both phases and the matching CompletedWithStaleData retry record. Missing or malformed dates cannot establish eligibility |
| Second-phase failure | The initial guard has the retry-marker handler. The callback inside publish_batch has no equivalent outer retry.stale handler. Do not count on a retry for a mid-render change, late second-phase error or malformed evidence |
| Manual override | The wrapper verifies the Fabric job's invokeType equals Manual using the actual pipeline and run IDs. It records SkippedByExplicitOverride and the reason. Delivery requires matching reason, IDs, today's Central date and manual verification. This bypass skips normal date checks and has no automatic two-day age ceiling on source data |
| Controller launch | Forces freshness and model refresh on, both override and fallback off. Warning batches are rejected before Gallery |

The fallback decision uses dated evidence. A failed optional source proof can also produce StaleDataError. Never infer publication success from fallback. Review the actual reason before use. The legacy string false/no/0 for freshness_required is translated by the wrapper and delivery expression to override with a default reason if blank. Prefer an explicit manual reason. Disabling retries alone leaves freshness enforced.

## OneLake evidence

Under the chosen output root, normally `LH_TV_Display/Files/TV-Display`, inspect these files in Explorer. A validation run has its own root and pointer.

```text
latest.json
freshness-retries/<pipeline-run-guid>.json
runs/<batch-id>/images/<logical-name>.png
runs/<batch-id>/manifest.json
runs/<batch-id>/_SUCCESS.json
runs/<batch-id>/_FAILED.json       (best effort on failure)
```

`validate_png` (415–444) accepts a PNG or single-PNG ZIP, checks 50 MiB limits and at most 50 million pixels, verifies and decodes with Pillow, then records dimensions, size and SHA-256. `publish_batch` (668–721) uses UTC timestamp plus a random suffix for batch IDs. exportedAtUtc is set when building the batch. It is not the inventory timestamp.

After validation, write images, succeeded manifest, success marker, then latest.json. These are separate writes. A failed export may leave incomplete files. Stop on contradictory markers or an unexpected pointer. Compare runId, pipelineRunId, environment, enabled rows, paths and hashes. The export pointer can advance before delivery fails. For the last accepted playlist, use the [deployment history](pisignage-api-and-deployment.md).
