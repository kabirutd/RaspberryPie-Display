# Operator procedures and troubleshooting

> Public edition. Target names, account values and recipient labels are examples. Use the approved configuration for actual values and activity names.

[Runbook](12_TV_Display_PiSignage_API_Runbook.md) · [Mappings](parameters-and-environment-mappings.md) · [Evidence](evidence-and-open-questions.md)

These are procedures for future authorized operations. No operation was executed for this handover. The examples follow repository contracts. Installed parameter parity and today's schedule are **[NOT VERIFIED]**. Enter overrides in the Run dialog for one invocation. Changing a saved default affects other callers.

## 1. Preview and run the chain

Use the [manual launcher guide](../crm-manual-controller.html), [launcher builder](../../fabric/build_crm_morning_controller.py) and [controller](../../fabric/crm_morning_controller.py).

1. Choose the intended workspace → PL_CRM_Morning_Readiness_Manual → Run. Check Monitor for active controller, Gold, TV and Gallery runs and inspect their timers. If the three child timers are enabled, controller preflight blocks. Establish ownership with the scheduler owner before launching. Keep SAP and Silver independent.
2. Preview with EXECUTE=false, MAX_WAIT_SECONDS=0, REQUEST_ID empty, DYNAMICS_REQUIRED=false. In history open Run_Manual_Readiness_Controller and inspect status, readiness, blockers, advisories and plannedStages. A green launcher can return Blocked. Preview uses compute and reads job evidence.
3. Resolve required SAP or conflicting-run blockers. When Dynamics is optional, missing Silver or CRM prerequisites can yield a Ready plan with Gold skipped. Confirm LatestAvailable OTD is acceptable. If Gold starts it must pass publication.
4. For a new run set EXECUTE=true, MAX_WAIT_SECONDS=600 and leave REQUEST_ID empty. The launcher sets RUN_MODE=manual. VALIDATION_ONLY=true isolates production TV output and Gallery destinations, disables Pi delivery, Gallery deletion/cleanup and Gallery email. Dev uses validation scope automatically. **Both paths can launch Gold, refresh production models and write SharePoint files.** Use section 2 for TV export without refresh. Use VALIDATION_ONLY=false in prod only for intended normal distribution.
5. Submit once. Capture the controller UUID, each accepted job ID and the exact batch. Check the controller journal, both model refreshes, strict Warehouse checks, TV child completion, Gallery child completion and the recipient evidence. A completed same-day request ID can return AlreadyCompleted. An incomplete ID cannot resume stages. A new ID means new work.
6. On NeedsReconciliation inspect `controller-<environment>/locks/last-owner.json`, morning.lock, the runs journal and Monitor. Resolve any SubmissionStarting state against actual child history before retry. Obtain an owner-reviewed lock recovery if needed. No automatic takeover is implemented.

## 2. Export only into a fresh dev location

In Data Platform - Dev & Test, select PL_TV_Display_Export_Parameterized → Run. Match both storage pairs and test configuration against the [mapping table](parameters-and-environment-mappings.md). Use the following partial parameter set with an unused folder name in place of the placeholder. Leave the injected run identifiers alone.

```json
{
  "environment": "test",
  "mode": "export",
  "output_files_path": "Files/TV-Display/validation/<unique-request>",
  "refresh_models_before_export": "false",
  "freshness_required": "true",
  "freshness_timezone": "America/Chicago",
  "freshness_override": false,
  "freshness_override_reason": "",
  "freshness_retry_enabled": "true",
  "freshness_retry_cutoff": "09:00",
  "freshness_retry_delay_seconds": "900",
  "freshness_final_fallback_enabled": false,
  "pisignage_enabled": false,
  "pisignage_dry_run": true,
  "pisignage_cleanup_enabled": false,
  "stale_notice_enabled": false
}
```

- Check the upstream gate before starting. Set upstream_ready to the string true only when required and supported by real evidence. Failure emails can still fire. stale_notice_enabled only controls stale notices.
- For page discovery alone choose validate. For data checks without PNG generation choose freshness. Both still use Fabric and Power BI. Only export can create the image set.
- Compare the isolated latest.json paths and success marker to the pipeline run. Check configured count, visual scope, filename, bytes, dimensions, hashes, both freshness phases and both Warehouse headers. Historical acceptance covered six images. Ensure the normal pointer stayed unchanged. The expected delivery result is Disabled.
- Stop on missing evidence, wrong environment, stale headers, contradictory markers or an unexpected delivery. Preserve the folder for diagnosis. See [export evidence](export-and-freshness.md).

## 3. Preview an existing batch

Use NB_PiSignage_Deploy in a separately authorized invocation. Inspect its saved parameter cell and credential binding first. For a direct run, avoid persisting one-off production settings through autosave. If no per-run parameter mechanism is available, stop and obtain an approved launcher. The ordinary TV pipeline generates a fresh export and overrides RUN_ID.

1. Supply the matching test profile from [targets](../../fabric/pisignage-targets.json), including its reference, unassigned playlist, group and JSON roster. Set SOURCE_FILES_PATH to the exact export root, REPORT_CONFIG_PATH to the config path relative to the lakehouse, and STATE_FILES_PATH to the stable reviewed state root.
2. Set ENABLED=True, DRY_RUN=True, CLEANUP_ENABLED=False and DEPLOY_GROUP=False for test. For an approved prod preview use the prod profile and DEPLOY_GROUP=True. Enter RUN_ID from the manifest and PIPELINE_RUN_ID from its pipelineRunId. Leave override and fallback false for a normal strict batch.
3. Require DryRunPassed, intended names, image count, playersOnline and piSignageMutationsPerformed=false. Check the dry-run result under the source root. Stop on unexpected consumers or ambiguous scope. This performs login and writes a result. It does not prove live upload capability.

## 4. Approved live push

Reconfirm the exact batch is still eligible and inspect the playlist backup, consumers and current jobs. For dev staging use DRY_RUN=False with DEPLOY_GROUP=False only on the unassigned pilot. For normal production use the mapped production group and playlist, DEPLOY_GROUP=True and DRY_RUN=False. Keep cleanup off for a targeted recovery until history is reviewed. A pipeline invocation instead uses pisignage_enabled=true and pisignage_dry_run=false with mode=export and generates a new batch.

Expect PlaylistAccepted for staging or DeploymentAccepted for group delivery. PreviouslyAccepted requires matching evidence. Compare the assets, slide timing and preserved schedule to the checkpoint. Check cleanup separately and [confirm player playback](player-and-hardware.md). Stop on any ambiguous POST. A direct deployment notebook run does not itself start Gallery or the TV pipeline's alert activities.

## 5. Add, remove or reorder a report page

1. Back up the actual dev reports.test.json and production reports.prod.json under Files/TV-Display/config privately. Inspect [normalization](../../fabric/export_engine.py) and the report's page metadata. Confirm the correct live report and workspace, especially after republishing.
2. In dev add an images entry following this illustrative shape. Replace placeholders. Retain any deliberate bookmark, exportFilters or identity requirements of the approved source.

```json
{"enabled":true,"workspaceId":"<dev-workspace-guid>","reportId":"<dev-report-guid>","pageId":"<internal-page-name>","pageName":"<exact-visible-title>","imageName":"operations-example.png","order":70,"duration":20}
```

3. For removal set enabled=false or remove the entry. Adjust numeric order for reordering. Update freshnessChecks or freshnessExemptReports if the report set changes. Check source report bindings, configured selection and Gallery labels. Delivery uses SLIDE_SECONDS globally. The next replacement drops assets outside the configured list.
4. Validate page lookup and strict export in dev, inspect each image, preview and test the unassigned playlist. Verify downstream Gallery selection if its audience changes. Freeze the accepted config and promote with production report/page bindings using section 12. Restore the backup if validation fails.

## 6. Add a plant, department or business unit

Review [snapshot_profiles.py](../../fabric/snapshot_profiles.py) and [expansion plan](../snapshot-naming-expansion-plan.html). The validator allows the reviewed site profile contracts. A new JSON name alone will fail. Existing scope includes all-plant FC Service and unchanged EPS. Confirm page filters and audience before reuse.

Define separate approved report configuration, export root, profile, display stem, recipients, SharePoint folder, playlist, group roster, credentials and allowed consumers. Keep deployment history scoped to the correct API and playlist. In dev extend the validator and mappings deliberately. Audit hardcoded report/model IDs, controller profiles, Gallery naming, cleanup ownership and the Azure three-item scope. Test isolation, including adding and retiring a page and verifying other audiences remain untouched. Do not copy Operations mail or production targets into a new pilot.

## 7. Change email recipients

- TV alert recipients use failure_watchdog_email and failure_owner_email. Review [builder](../../fabric/build_pisignage_deploy.py) and [YAML](../../fabric/azure-devops/tv-display.parameters.yml) together. Inspect both failure branches and stale notices after mapping. A temporary Run override applies to that invocation.
- Gallery distribution uses `Files/TV-Display/gallery-automation-dev/config/email.dev.json` and the corresponding `gallery-automation-prod/config/email.prod.json` under Files/TV-Display. See [Gallery email](../gallery-daily-email.html) and [recipients](../../fabric/gallery_delivery_email.py). Back up privately. Update recipients and approvedRecipients together. They must match after normalization, with 1–50 unique approved company addresses. Confirm access to all images and the SharePoint links.
- Use no-send validation first and an authorized self-only email test before broader rollout. Check provider acceptance and actual receipt separately. Restore the prior configuration on mismatch. Do not edit shared PL_Email to change Gallery distribution.

## 8. Handle late data or an approved manual override

Check the [freshness decision table](export-and-freshness.md), Central business date, exact SAP publication, model refresh ID, current published inventory timestamp, retry journal and failed phase. If the upstream data is now available, run strict recovery first. The controller always rejects warning batches.

For a separately approved exception, use a **manual TV pipeline invocation** with the isolated settings in section 2 and the following replacements. Use a real reason identifying the incident and evidence.

```json
{"mode":"export","freshness_required":"true","freshness_override":true,"freshness_override_reason":"<approved incident and reason>","freshness_retry_enabled":"false","freshness_final_fallback_enabled":false}
```

Expect SkippedByExplicitOverride with matching Manual invocation, current Chicago date, pipeline ID evidence and reason. Verify the images manually. Any delivery must use the matching evidence and separately approved live settings. Do not fabricate dates, change saved defaults or force the controller to accept it. If verification fails, hold the previous playlist.

## 9. Diagnose by symptom

The escalation roles below are suggested contacts. Named support assignments are **[NOT VERIFIED]**.

| Symptom | Evidence and response | Suggested owner |
|---|---|---|
| Controller Blocked | Inspect active jobs, child schedules and publication activities. Resolve duplicate ownership before launching | Fabric scheduler owner |
| StaleDataError | Compare both Warehouse dates and retry journal. Verify publication and model framing. Retry strictly once ready | SAP and BI owners |
| Missing beforeExport evidence | Check batch, manual flag, reason and pipeline run provenance. A disabled check alone cannot supply delivery evidence | TV developer |
| 401/403 on pages, queries or export | Identify failing API and runtime identity. Check report access, model Read + Build, service principal eligibility and applicable tenant allow-list. Token scopes alone do not prove authorization | Fabric admin |
| 429, timeout or capacity failure | Check export ID, capacity and concurrent requests. Allow bounded backoff, then reconcile accepted requests before resubmission | Capacity admin |
| Invalid JSON conversion before Python | Check pipeline String default, @string expression and actual notebook cell. Use JSON text for lists and actual Boolean flags | Pipeline owner |
| OTP, missing token or login failure | Stop repeated sign-ins. Check the approved connection, account owner and new-location policy. Never place codes or passwords in the notebook | IT and piSignage support |
| Wrong image or partial folder | Compare run IDs, manifest mapping, hash, report filters and headers. Quarantine the batch operationally and preserve the last accepted set | BI developer |
| Group or consumer mismatch | Check exact roster, assignments, labels and allowed consumers. Hold publication until reviewed | Signage admin |
| Offline or old slides | Compare deployed playlist, cached files, clock and window. Check physical display after reconnection | Site IT |
| Successful TV but missing Gallery/email | Inspect controller stage, exact BATCH_ID, warning policy, SharePoint copy results, send flags, recipients and mail receipt | Gallery owner |

## 10. Recover a partial delivery

Trace [checkpoint states](pisignage-api-and-deployment.md) using the original source root and target key. Preserve logs privately. If export succeeded and no mutation was attempted, fix authentication or configuration, recheck age and provenance, then preview the same batch. If a write was attempted, compare pendingFilename, uploaded inventory, registered metadata, previousPlaylist, newAssets, and saved/deployed group rows. A timeout can conceal success.

If the accepted checkpoint and playlist agree, avoid another upload. If only cleanup failed, use section 11. For pending writes or retained locks, reconcile with the signage and storage owners. A partial checkpoint cannot be resumed blindly by changing IDs. No supported automatic journal repair was found. When a fresh export is needed, resolve outstanding state first.

## 11. Preview cleanup or recover a retired file

Use [plan_cleanup](../../fabric/pisignage_cleanup.py) on a private offline copy of accepted records, audits, recovery holds, full playlist rows, groups and inventory. Compare kept run IDs, candidates and shared references. Verify each recovery PNG against its recorded hash and size. The separate [preview helper](../../fabric/pisignage_cleanup_preview.py) has a different history contract. DRY_RUN skips cleanup entirely. Never interpret a preview as deletion authorization.

For a missing asset, find the accepted batch recovery entry and verified bytes. Review whether the filename is still in use, restore through the approved signage process and verify playlist and group read-back. Exact high-level restore tooling is **[NOT VERIFIED]**. Do not clear an uncertain audit or replay a DELETE. OneLake retention previews are separate from piSignage cleanup.

## 12. Release or roll back

1. In VS Code start from the intended Git branch. Review git status, git diff and file history. Inspect [project workflow](../../AGENTS.md), [promotion code](../../fabric/promote_frozen_tv_release.py), [mapping checks](../../fabric/pisignage_promotion.py) and [verification](../../fabric/verify_frozen_tv_release.py). The older release_promotion.pipeline_for_target accepts only one activity. It cannot represent the integrated pipeline.
2. Back up dev and target definitions, config, schedule payloads and normal pointers privately. Work in dev with its schedule off. Test the actual affected artifacts in an isolated run. For delivery releases include dry run, exclusive-lock check, approved unassigned pilot, repeat handling and alert acceptance. Record each run and hash. Freeze that exact version. Retest after any drift.
3. Compare mapped production workspace, lakehouse, report IDs, notebook activities, credential references, nested mail calls, audience and safeguards. Preserve intentional model bindings. Review the actual promotion context and installation method. The Python helper writes cloud definitions/config and requires supplied context. It is not a standalone shell command. Do not run a second Azure publish over an accepted Fabric release.
4. After release authorization, apply only the frozen mapped changes, then read them back. Repeat isolated production acceptance with the production profile and unique validation root. Verify every configured image and both date checks, compare schedules, normal pointers, identities and target definitions. Document distribution separately. Keep DW_Gold and unrelated model definitions untouched.
5. If validation fails, stop further delivery. Check for intervening edits before restoring only affected target definitions/config from the matched backup. Verify hashes, report bindings and isolated export. A Git revert alone does not restore live content. For playlist rollback inspect previousPlaylist and previousGroup, confirm all previous assets exist or recover them, preserve any later schedule edits, then have the approved operator restore and deploy the intended group. Confirm on-device playback. Escalate ambiguous writes instead of assuming rollback.

For Microsoft 365 Copilot, provide only approved redacted excerpts. A useful request is “Compare these two parameter manifests by name, type and environment. Identify drift and cite each row. Mark missing evidence.” Review the answer against the files and Fabric history. Access to local projects, private Git or runtime logs depends on the available connections.
