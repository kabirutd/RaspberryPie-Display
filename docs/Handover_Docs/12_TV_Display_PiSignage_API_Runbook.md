# TV Display and piSignage API automation: end-to-end runbook

> Public edition. Target names, account values and recipient labels are examples. Use the approved configuration for actual values and activity names.

> Based on the local repository and dated release records. See the [evidence register](evidence-and-open-questions.md) for the inspected revision and verification limits. Current live state is **[NOT VERIFIED]**.

## Operating model

Fabric exports configured Power BI pages into a complete, validated PNG batch in OneLake. The TV pipeline passes that exact batch to `NB_PiSignage_Deploy`. Delivery verifies the report/page mapping, hashes, source age, freshness evidence and approved group membership, then uploads timestamped PNG assets, updates the playlist, and requests group deployment. The player must download the assets and enter its playback window before screen playback is established.

Using illustrative names, the reviewed target profile specifies production playlist **Example-Operations**, group **Example-Group**, and player **ExamplePlayer**. Dev uses the separate **Example-Staging** playlist, which must be unassigned when staging. The historical acceptance runs used six PNGs. The image count is configurable. See [source mappings](parameters-and-environment-mappings.md).

## Read this before running anything

1. Confirm workspace, intended output root, exact batch and target profile. Never identify the latest batch by folder modification time.
2. Inspect live schedules and active jobs in Fabric. The controller requires standalone Gold, TV and Gallery timers to be off. Older docs record those timers being re-enabled. Do not launch a competing controller or silently disable timers.
3. Keep dev unscheduled and test in an isolated validation folder. A dev report may still use a production model. A model refresh in dev can therefore refresh production data.
4. A piSignage dry run authenticates and can trigger OTP. It also writes a OneLake result. It is not the same as a read-only documentation scan.
5. Live delivery and cleanup are separate risks. Keep cleanup off during a delivery-only recovery until its history is reviewed.
6. A failure after a playlist write can leave a changed playlist. There is no blanket automatic rollback guarantee. Inspect the journal before retrying.

## Where to start

- **Whole chain:** `PL_CRM_Morning_Readiness_Manual` is the documented manual launcher for `NB_CRM_Morning_Readiness`. Preview with `EXECUTE=false`. Execute only after resolving blockers. [Detailed procedure](operations-and-troubleshooting.md).
- **Images only:** manually run the actual dev export pipeline with `mode=export`, isolated `output_files_path`, and `pisignage_enabled=false`. [Acceptance parameters](operations-and-troubleshooting.md).
- **Delivery only:** use the actual deployment notebook with an explicit accepted `RUN_ID` and matching pipeline provenance. Start with Boolean `DRY_RUN=True`. [Deployment procedure and restrictions](pisignage-api-and-deployment.md).
- **Gallery only:** use its existing daily pipeline with explicit `BATCH_ID`. The controller sets `RESOLVE_LATEST_BATCH=false` and `ALLOW_WARNING_BATCH=false`. Do not assume a direct TV pipeline run also publishes Gallery/email.

## Freshness and retries

The later Warehouse-first release notes describe today's Warehouse inventory snapshot as blocking and OTD as latest available/advisory. The generic export engine supports configuration-driven watermarks and verified unchanged-source receipts. The exact live `reports.prod.json` queries and exemptions were not retrieved in this scan: **[NOT VERIFIED]**. Do not substitute pipeline completion time for the report's inventory timestamp.

`America/Chicago` handles CST and CDT. The pipeline template has a ten-minute in-attempt wait, fifteen-minute stale retry delay, four-attempt limit and 09:00 cutoff defaults. Actual launch times depend on schedules and overrides. The strict controller explicitly disables manual override and stale fallback. A separate final fallback is available only with terminal-attempt evidence and a maximum of two Central calendar days. [Full policy and limitations](export-and-freshness.md).

## Completion means more than a green pipeline

Record: controller request ID (if used), exact TV pipeline run ID, batch ID, successful manifest and `_SUCCESS.json`, every configured PNG's hash/size/dimensions, before/after freshness evidence, delivery journal status, playlist/group read-back, and separate player receipt or visual confirmation. Gallery and email need their own evidence. API acceptance is not physical playback or mailbox delivery.

## Release and maintenance boundaries

Use dev first, freeze the tested definitions/configuration, explicitly map production resources, back up targets, verify read-back, and run isolated production acceptance. Keep shared model definitions, schedules and DW_Gold outside report/TV changes unless separately authorized. YAML mappings only work when the corresponding deployment tooling applies them. `environment=prod` alone does not remap IDs.

See [architecture](architecture-and-orchestration.md), [full parameter inventory](parameters-and-environment-mappings.md), [troubleshooting](operations-and-troubleshooting.md), and [evidence/gaps](evidence-and-open-questions.md). Preserve credential references privately. Never paste credentials into Copilot, source control or these docs.
