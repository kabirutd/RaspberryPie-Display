# Architecture and orchestration

> Public edition. Target names, account values and recipient labels are examples. Use the approved configuration for actual values and activity names.

> Based on the local repository and dated release records. See the [evidence register](evidence-and-open-questions.md) for the inspected revision and verification limits. Current live state is **[NOT VERIFIED]**.

## Source map and diagrams

Primary sources include [fabric/build_pisignage_deploy.py](../../fabric/build_pisignage_deploy.py) (line 44, `pipeline`), [fabric/crm_morning_controller.py](../../fabric/crm_morning_controller.py) (line 118, `Controller`), [fabric/build_crm_morning_controller.py](../../fabric/build_crm_morning_controller.py) (line 1). The base [pipeline template](../../fabric/pipeline-content.template.json) has only the export activity and an older description saying delivery is absent. The builder adds delivery, alert and stale-notice branches. It is not evidence that the export-only template is the installed production definition.

```mermaid
flowchart LR
 SAP[SAP publication] --> C[Readiness controller]
 SIL[Dynamics Silver eligibility] --> C
 C -->|CRM ready| GOLD[CRM Gold and Verify_CRM_Publication]
 GOLD --> TV[TV export pipeline]
 C -->|Dynamics optional: record OTD LatestAvailable| TV
 TV --> EXP[Model refresh if requested and report freshness]
 EXP --> PNG[Complete OneLake PNG batch]
 PNG --> PI[Validated piSignage delivery]
 PI --> PLAYER[the target player download and scheduled playback]
 TV -->|exact accepted TV batch through controller| GAL[SharePoint Gallery pipeline]
 GAL --> MAIL[Configured gallery email]
```

```mermaid
flowchart TD
 E[Export_Report_Images_To_OneLake] -->|Succeeded| D[NB_PiSignage_Deploy]
 E -->|Failed after retry policy| EW[Export_Failed_Watchdog]
 EW -->|Completed| EK[Export_Failed_Owner]
 EK -->|Completed| EF[Export_Failed_Propagate: Fail]
 D -->|Failed| DW[Delivery_Failed_Watchdog]
 DW -->|Completed| DK[Delivery_Failed_Owner]
 DK -->|Completed| DF[Delivery_Failed_Propagate: Fail]
 D -->|Succeeded| N[Stale_Data_Notice: IfCondition]
 N -->|warning enabled and stale fallback published| W[Stale_Data_Watchdog then Stale_Data_Owner]
```

## TV pipeline activity contract

| Activity | Implementation and dependencies | Policy in repository |
|---|---|---|
| Export_Report_Images_To_OneLake | TridentNotebook, initial activity | 3-hour timeout. Retry=3, 900 seconds. Retry condition contains `TV_DISPLAY_STALE_RETRYABLE:`. Secure input/output |
| NB_PiSignage_Deploy | TridentNotebook, export Succeeded | 1-hour timeout. Retry=0. Secure input/output |
| Export_Failed_Watchdog / Export_Failed_Owner | Existing mail pipeline invoked for one recipient at a time | First depends on export Failed. Second on first Completed. waitOnCompletion=true. Retry=0 |
| Delivery_Failed_Watchdog / Delivery_Failed_Owner | Same mechanism for delivery failure | First on delivery Failed. Second on first Completed |
| *_Failed_Propagate | Fail activity | Completed dependency after second email. Preserves parent failure even if alerts succeed |
| Stale_Data_Notice | IfCondition after successful delivery | Checks stale_notice_enabled and export exit freshnessStatus=PublishedWithStaleData. Sequential notice recipients |

Builder sets pipeline concurrency=1. No TV-level ForEach is generated: the export engine iterates configured pages in Python. Delivery uploads that selected list in Python. The separate Gallery uses its own manifest-driven copy/ForEach logic ([gallery_manifest_pipeline.py](../../fabric/gallery_manifest_pipeline.py)). Do not confuse this with TV export.

Export result leaves the notebook through `notebookutils.notebook.exit(json.dumps(result))`, not an assumed `mssparkutils` call. The delivery activity uses:

```text
@if(equals(pipeline().parameters.mode,'export'),string(json(activity('Export_Report_Images_To_OneLake').output.result.exitValue).runId),'')
```

`PIPELINE_RUN_ID=@pipeline().RunId`. Delivery rejects a mismatched manifest run. Delivery is enabled by `mode=export AND pisignage_enabled`. Delivery returns its own JSON exit result.

The two alert destinations come from `failure_watchdog_email` and `failure_owner_email`. Mail is routed through the supplied existing email activity template and mapped PL_Email pipeline. No new SMTP mailbox is implemented here. A notification failure does not establish that someone was alerted. The separate Gallery email recipient JSON is unrelated to these TV failure recipients.

## Readiness controller

Sources include [fabric/crm_morning_controller.py](../../fabric/crm_morning_controller.py) (line 52, `readiness`) and `Controller.preflight`, `launch_and_wait`, `run`.

- SAP needs an eligible same-day run at/after 04:45 and successful `Publish_Batch`.
- Silver needs latest same-day eligibility at/after 06:00 and `Call Notebook RefreshMaterializedViews`. Scheduled mode additionally verifies the scheduled 6 AM run. Manual mode accepts the exact eligible successful manual run.
- Default generated `DYNAMICS_REQUIRED=False` makes Silver/CRM issues advisory for TV. If CRM sources are ready, Gold is launched and must complete `Verify_CRM_Publication`. Otherwise Gold is skipped and OTD is recorded `LatestAvailable`. A Gold job actually submitted is not silently ignored if it fails.
- Controller preflight blocks active children, enabled standalone child timers and conflicting controller runs. Scheduled mode also blocks same-day child runs to prevent duplicate delivery.
- Initial scheduled readiness window is 07:15 to before 09:00. Scheduled child launch guard is before 10:00. Each child can be awaited for up to 7200 seconds, polling every 30 seconds. This is not a promised fixed finish time.
- Model-refresh and strict freshness overrides are mandatory for controller-launched TV: refresh true, freshness true, manual override false, final fallback false.
- It validates exact TV run/batch, both approved completed model refreshes, both same-day freshness phases, and no warning batch before Gallery. Gallery gets explicit BATCH_ID with latest selection and warning acceptance off.
- Journals are under `Files/TV-Display/controller-<environment>/runs/<requestId>.json`. Failed attempted submission keeps its marker and NeedsReconciliation. Do not clear it on an elapsed-time assumption.

Dev profiles intentionally read production SAP publication/model data for TV while keeping dev CRM eligibility separate. Full-chain validation can still refresh the production models and upload to isolated SharePoint validation folders. It is not a no-write preview.

## Compute and scheduling evidence

The deployment notebook builder declares Synapse PySpark. The controller release guide describes Python 3.12 orchestration. No shared `sessionTag` or High Concurrency setting was found in the reviewed Python/JSON/YAML sources. Live compute/session-sharing configuration is **[NOT VERIFIED]**. No setup is required by assumption.

Older docs mention 7:00, 7:30, 8:00 and separate Gallery times. Later controller docs record a competing-timer conflict. The Dec 28 WIP release guide records TV enabled at 07:15 at its preflight. These are historical observations, not today's audit. Current schedule enablement/owners/overrides are **[NOT VERIFIED]**. Do not resolve this by editing schedules during handover.
