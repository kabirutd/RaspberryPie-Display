# Evidence register and open questions

> Public edition. Target names, account values and recipient labels are examples. Use the approved configuration for actual values and activity names.

[Runbook](12_TV_Display_PiSignage_API_Runbook.md) · [Index](README.md)

The original local scan began December 30, 2026, at approximately 22:42 UTC. The working branch was codex/gallery-profile-latest at 3d9c417b407ca1676035a6a591e5084b5a35948d. The Warehouse WIP guide is included in documentation merge b53ac5e. This scan did not switch branches, fetch remote files or claim that this checkout matches the deployment.

## How to interpret the records

- **Repository** means a behavior found in the named source or generated artifact. The local snapshot hashes below cover file bytes including line endings. Cloud definition hashes may use a different normalization.
- **Historical** means a result described by an existing release record. The scan did not repeat those operations. Private evidence is referenced by location only.
- **[NOT VERIFIED]** means there was no suitable current read-back. No live service calls, login, job execution, API probes, SQL operations or cloud changes were performed. No directly connected Fabric definition reader was available. The module checks were limited to local text, JSON and static syntax inspection.
- **Operator guidance** describes future actions. Roles, rollout decisions and incident responses require judgment against the actual environment.

## Release timeline

| Historical evidence | What it supports and where it stops |
|---|---|
| Dec 5 and 7, private release receipts | Earlier report mappings, six-image migration, freshness rollout and identity caveats. The Dec 5 delivery item predates the integrated deploy mapping |
| [Dec 9 release](../release-2026-12-09.html) | String roster correction, player target, group sharing, two accepted batches, later TV_OFF and offline eligibility |
| [Dec 10 recovery](../warehouse-freshness-recovery.html) | Warehouse inventory gates, OTD advisory policy and isolated acceptance. An offline player left playback unconfirmed |
| [Dec 14 controller](../crm-manual-controller.html) | Manual launcher, optional Dynamics, strict exact-batch validation and historical source failures. Optional routing did not repair the sources |
| [Dec 15 schedule audit](../production-schedule-verification.html) | Successful live manual chain and competing timers. The controller-only schedule description cannot establish current ownership |
| [Gallery naming](../../fabric/gallery_filenames.py) and [compatibility copy](../../fabric/gallery_latest_pipeline.py) | Profile-specific Latest and legacy compatibility behavior. Confirm actual Gallery job and recipient evidence separately |
| [Dec 28 WIP release](../warehouse-total-wip-goal-dev.html) | Previous report-only release. Both isolated runs passed six PNGs and date checks. No playlist, Gallery or email update in that acceptance. The report records the TV timer enabled at 07:15 Central at preflight |

## Checks before relying on a live deployment

| Unresolved question | Read-only evidence to request or inspect | Why it matters |
|---|---|---|
| **[NOT VERIFIED]** Which scheduler owns today's chain? | In each workspace inspect controller and Gold, TV, Gallery schedules, ownership, override payloads and latest invocation types. Record the observation time with zone | The controller refuses competing child timers. A successful standalone TV job can coexist with a failed controller |
| **[NOT VERIFIED]** Which versions are installed? | Compare parameter cells, activity dependencies, base types, retry expressions, notebook IDs, external references, compute settings, session tags and exported definitions with the source hashes | The portable pipeline template excludes delivery and the historical mixed-media HTML differs from the PNG runtime |
| **[NOT VERIFIED]** What is enabled in OneLake? | Inspect both private report configs, explicit rules and exemptions, report/page bindings, pointers, markers and prior receipt paths without running a notebook | Establish actual count, ordering, freshness query and correct model workspace |
| **[NOT VERIFIED]** Which identity and endpoints work today? | Inspect the saved activity connection type, authentication mode, owners and existing permission records without retrieving secrets. Check prior errors and accepted jobs | Ownership alone does not establish runtime eligibility. See [identity history](../dev-prod-release.html) |
| **[NOT VERIFIED]** Which player and shared consumers are active? | Obtain a current inventory, deployed schedule and device receipt from the signage owner. Compare to the profile and accepted asset set | A shared playlist update may affect additional audiences. Playback requires separate proof |
| **[NOT VERIFIED]** What is the recovery state? | Inspect most recent accepted checkpoint, recovery hashes, uncertain audit, active marker and locks. Check backups before any rollback | Older delivery records and modified times cannot prove safe deletion |
| **[NOT VERIFIED]** Which publishing route is authorized today? | Compare actual Azure Git items, release acceptance input and environment approval history with [Azure documentation](../azure-devops-tv-mappings.html) | Validation-only success is insufficient evidence of publication |

For the next private handoff record the observation time, workspace, item ID, revision, activity input types, trigger and owner, controller request, TV run, batch, date checks, deployment state, actual player evidence, Gallery job and mail outcome. Redact private screenshots, query rows and credential values before sharing.

## Local file fingerprints

| Source | SHA-256 |
|---|---|
| [AGENTS.md](../../AGENTS.md) | 746816b5bcc90e6d2959c39ab52d8a1bd1cf2855ccbcfecdbc72fa0c43ad9010 |
| [fabric/build_bundle.py](../../fabric/build_bundle.py) | 72dc74edf708d826a1d043a4a0b77aa11f0af087e834e57ce38979eb331fea32 |
| [fabric/export_engine.py](../../fabric/export_engine.py) | 494669b26b51dbc9d86a11fe1a5dea4875695cb29fc6a3de6ad7e7187003c12c |
| [fabric/NB_TV_Display_Export_Pilot.ipynb](../../fabric/NB_TV_Display_Export_Pilot.ipynb) | 550e596473be0d166eb20f0667176ca44c1eb9702772025bd5c224e3b31bed98 |
| [fabric/pipeline-content.template.json](../../fabric/pipeline-content.template.json) | d1d1cc3060599bf4f1bff529efe697b4dd7fec4c40a9cd024e950e273c097792 |
| [fabric/build_pisignage_deploy.py](../../fabric/build_pisignage_deploy.py) | ee982db3484ad4cd655753f4fd2f15e82053b6d998c8943af5e24d4ab5bef54c |
| [fabric/NB_PiSignage_Deploy.ipynb](../../fabric/NB_PiSignage_Deploy.ipynb) | cc6e79a013eb380dbfdfaf8ca3c16e76ad76bf53ccf499ce8ed893593ead676e |
| [fabric/pisignage_deploy.py](../../fabric/pisignage_deploy.py) | ebd77fc2334f5e740eb2356b39421db8b1937c42ddca2c76c09a3a5ed6707aab |
| [fabric/pisignage_delivery.py](../../fabric/pisignage_delivery.py) | 950b29f7307e324b9cb4d6f2899a6824078cf166c53c271642de33e3841fe917 |
| [fabric/pisignage_cleanup.py](../../fabric/pisignage_cleanup.py) | 0136bb6831f9f60c8efbd9d31d0703c49651b4065710ca4639880591b348057a |
| [fabric/pisignage-targets.json](../../fabric/pisignage-targets.json) | 4bf42861204c24770900bca47e4823d64098b67c3e58e2559ca2a4287712eaa7 |
| [fabric/retention_preview.py](../../fabric/retention_preview.py) | 3d77876e3eaaee4c9c4a18365feb786ae7dd625f11103e57c9b6cd0511a1bfea |
| [fabric/crm_morning_controller.py](../../fabric/crm_morning_controller.py) | 81a40564c4cae175553781bf2fc970b346f8d2bf2f2b6f4fe4312f9458ff19b5 |
| [fabric/build_crm_morning_controller.py](../../fabric/build_crm_morning_controller.py) | 3a934c109d2fb68fe8f70af895c99c2d985e3cd4dad5bff5927f25be7e90da29 |
| [fabric/NB_CRM_Morning_Readiness.template.ipynb](../../fabric/NB_CRM_Morning_Readiness.template.ipynb) | 7319ca95e230769f989647ad347877046b975b0791ea66ee68b839b236829371 |
| [fabric/promote_frozen_tv_release.py](../../fabric/promote_frozen_tv_release.py) | 89f097356a294f5b2d1f5b8dd3f55ab8c57de02ddab19335c5b11e88207c39d4 |
| [fabric/pisignage_promotion.py](../../fabric/pisignage_promotion.py) | 52b015377d406d776021546fcbfe9fc1380fc5a533b3f5305fc1cf93cb286c82 |
| [fabric/azure-devops/tv-display.parameters.yml](../../fabric/azure-devops/tv-display.parameters.yml) | dd2e7e8d989d3f7bf99677508c28ce3eb1b69fec89c8339ac79b9b5ad6323e15 |
| [fabric/azure-devops/deploy-tv-display.py](../../fabric/azure-devops/deploy-tv-display.py) | 24a4124c709a77d0ed2e29fc436099c36ed5889a836bb1d62867cf54474ddf23 |
| [fabric/azure-devops/deploy-tv-display.yml](../../fabric/azure-devops/deploy-tv-display.yml) | 1ba1ab91120bd17d44007732a2446f9953d927193f817685a15fc9cde56b8552 |
| [fabric/sharepoint_gallery.py](../../fabric/sharepoint_gallery.py) | ed6803127fd946898b0eeb998e320d9f522d215d6ebc82fafb870e4e7dc0b161 |
| [fabric/gallery_delivery_email.py](../../fabric/gallery_delivery_email.py) | a8e3d82099626b024f80ae63425680ab9aea6fa7156192baa5e56a45fd32866a |
| [fabric/snapshot_profiles.py](../../fabric/snapshot_profiles.py) | 5f6c20898afcabfa4fcab9c6d88b85d51765b6198298f39dea9390fcd27de236 |
