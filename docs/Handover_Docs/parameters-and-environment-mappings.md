# Parameters, environment mappings and authentication

> Public edition. Target names, account values and recipient labels are examples. Use the approved configuration for actual values and activity names.

> Based on the local repository and dated release records. See the [evidence register](evidence-and-open-questions.md) for the inspected revision and verification limits. Current live state is **[NOT VERIFIED]**.

## Precedence and types

A direct notebook run uses its saved parameter cell. A pipeline activity supplies Base parameters for that run. Pipeline Run-dialog values override pipeline defaults. Schedule executionData may supply further run values: actual saved schedule payloads were not read here (**[NOT VERIFIED]**). Editing pipeline defaults does not rewrite the notebook parameter cell. Builders and templates describe generated artifacts, not automatically synchronized cloud objects.

Export supports case-insensitive trimmed true/false, yes/no and 1/0 through `as_bool`. Delivery requires real Booleans for DRY_RUN, DEPLOY_GROUP, cleanup, override and fallback. JSON-list parameters must be strings containing JSON, not native arrays. `EXPECTED_PLAYER_NAMES_JSON='["ExamplePlayer"]'` is valid notebook source. Its pipeline String value is `["ExamplePlayer"]`. The activity expression explicitly calls `@string(...)`.

## Export inventory

Sources include [build_bundle.DEFAULTS and RUNTIME](../../fabric/build_bundle.py), [export notebook parameter cell](../../fabric/NB_TV_Display_Export_Pilot.ipynb), and [pipeline template](../../fabric/pipeline-content.template.json). Cloud item name NB_TV_Display_Export_Parameterized differs from the portable file's Pilot name.

| Parameter | Notebook source default / Python type | Base pipeline type / default | Purpose and safe-run guidance |
|---|---|---|---|
| `environment` | `'test'` / str | String / `'test'` | test or prod. Must agree with selected report configuration |
| `mode` | `'validate'` / str | String / `'validate'` | validate only resolves pages. Freshness checks dates. Export writes PNGs |
| `config_workspace_id` | `''` / str | String / `''` | Explicit configuration workspace GUID. Map for environment |
| `config_lakehouse_id` | `''` / str | String / `''` | Explicit configuration lakehouse GUID. Map for environment |
| `config_files_path` | `'Files/TV-Display/config/reports.test.json'` / str | String / `'Files/TV-Display/config/reports.test.json'` | Private report configuration JSON. Test to prod path mapping |
| `output_workspace_id` | `''` / str | String / `''` | Explicit output workspace GUID |
| `output_lakehouse_id` | `''` / str | String / `''` | Explicit output lakehouse GUID |
| `output_files_path` | `'Files/TV-Display'` / str | String / `'Files/TV-Display'` | Use Files/TV-Display/validation/<unique-test> for isolated acceptance |
| `source_workspace_override` | `''` / str | String / `''` | Optional report workspace override. Review all report bindings |
| `report_overrides_json` | `'{}'` / str | String / `'{}'` | JSON object mapping report IDs, optionally workspace. Not a JSON array |
| `upstream_ready` | `'false'` / str | String / `'false'` | Only confirms caller readiness if configuration requires it. Not data-freshness proof |
| `export_timeout_seconds` | `'1200'` / str | String / `'1200'` | 30–7200 seconds. Covers export/refresh timeout calls |
| `poll_seconds` | `'10'` / str | String / `'10'` | 1–60 seconds API polling |
| `pipeline_run_id` | `''` / str | String / `''` | Activity injects @pipeline().RunId. Do not invent provenance |
| `auth_mode` | `'notebook'` / str | String / `'notebook'` | notebook default or optional service_principal branch |
| `tenant_id` | `''` / str | String / `''` | Used only by service_principal branch |
| `client_id` | `''` / str | String / `''` | Used only by service_principal branch |
| `key_vault_url` | `''` / str | String / `''` | Used only by optional service_principal branch. Not required in notebook mode |
| `client_secret_name` | `''` / str | String / `''` | Secret reference only in optional service_principal branch |
| `freshness_required` | `'true'` / str | String / `'true'` | Keep true. False is translated to guarded manual override by notebook runtime |
| `freshness_timezone` | `'America/Chicago'` / str | String / `'America/Chicago'` | Must be America/Chicago |
| `freshness_wait_seconds` | `'600'` / str | String / `'600'` | 0–3600 seconds in-attempt wait. A populated fallback decision shortens the second check |
| `freshness_poll_seconds` | `'30'` / str | String / `'30'` | 1–300 seconds freshness polling |
| `freshness_retry_enabled` | `'true'` / str | String / `'true'` | Use with actual pipeline bounded retry policy, not direct standalone retry expectation |
| `freshness_retry_cutoff` | `'09:00'` / str | String / `'09:00'` | HH:MM Central. Default 09:00 |
| `freshness_retry_delay_seconds` | `'900'` / str | String / `'900'` | 1–3600 seconds. Default 900 must agree with activity policy |
| `freshness_override` | `'false'` / str | String / `'false'` | Explicit manual-only recovery. Verified job metadata and reason required |
| `freshness_override_reason` | `''` / str | String / `''` | 1–500 characters, matches export and delivery evidence |
| `pipeline_id` | `''` / str | String / `''` | Activity injects @pipeline().Pipeline. Needed for manual job metadata lookup |
| `freshness_final_fallback_enabled` | `'false'` / str | String / `'false'` | Off in portable default and strict controller. Requires bounded retries |
| `freshness_final_fallback_max_age_days` | `'2'` / str | String / `'2'` | 0–2 Central calendar days. Not batch export age |
| `refresh_models_before_export` | `'false'` / str | String / `'false'` | Off in portable default. Strict controller forces true. Can affect prod models from dev |

## Delivery notebook inventory

These are `pisignage_deploy.PARAMETERS` defaults, also found in the generated notebook. Environment profiles override targets. Pipeline aliases are listed below. Defaults with blank IDs are deliberately incomplete.

| Parameter | Source default | Purpose / pipeline input |
|---|---|---|
| `ENABLED` | `True` | mode=export AND pisignage_enabled |
| `DRY_RUN` | `True` | pisignage_dry_run. Real Bool |
| `ENVIRONMENT` | `'test'` | environment |
| `SOURCE_WORKSPACE_ID` | `''` | output_workspace_id |
| `SOURCE_LAKEHOUSE_ID` | `''` | output_lakehouse_id |
| `SOURCE_FILES_PATH` | `'Files/TV-Display'` | output_files_path |
| `RUN_ID` | `''` | exact export exit runId |
| `PIPELINE_RUN_ID` | `''` | @pipeline().RunId |
| `REPORT_CONFIG_PATH` | `'Files/TV-Display/config/reports.test.json'` | config_files_path |
| `BASE_URL` | `'https://pisignage.com/api'` | pisignage_base_url |
| `USERNAME` | `'configured-api-user'` | pisignage_username |
| `CREDENTIAL_CONNECTION_ID` | `''` | pisignage_connection_id. Approved saved Fabric connection |
| `PLAYLIST_NAME` | `''` | pisignage_playlist |
| `GROUP_NAME` | `''` | pisignage_group |
| `GROUP_ID` | `''` | pisignage_group_id |
| `EXPECTED_PLAYER_NAMES_JSON` | `'["ExamplePlayer"]'` | pisignage_players_json via @string |
| `SLIDE_SECONDS` | `20` | pisignage_slide_seconds. 1–3600 |
| `MAX_SOURCE_AGE_HOURS` | `12` | pisignage_max_age_hours. >0 and <=24 |
| `DEPLOY_GROUP` | `True` | pisignage_deploy_group. Production must be true |
| `ALLOWED_PLAYLIST_GROUP_IDS_JSON` | `'[]'` | pisignage_allowed_group_ids_json. Explicit shared consumers |
| `STATE_FILES_PATH` | `'Files/TV-Display'` | pisignage_state_files_path. Stable state independent of output root |
| `CLEANUP_ENABLED` | `False` | pisignage_cleanup_enabled |
| `CLEANUP_KEEP_BATCHES` | `2` | pisignage_cleanup_keep_batches. 2–30 |
| `CLEANUP_MAX_DELETE_FILES` | `50` | pisignage_cleanup_max_delete_files. 1–500 |
| `FRESHNESS_OVERRIDE` | `False` | effective pipeline override, including false freshness_required compatibility |
| `FRESHNESS_OVERRIDE_REASON` | `''` | effective matching reason |
| `FRESHNESS_FINAL_FALLBACK_ENABLED` | `False` | freshness_final_fallback_enabled |
| `FRESHNESS_FINAL_FALLBACK_MAX_AGE_DAYS` | `2` | freshness_final_fallback_max_age_days. <=2 |

## Parameters added or replaced by the pipeline builder

Sources include `build_pisignage_deploy.pipeline`, local `additions` dictionary. Expressions referencing target are resolved from `pisignage-targets.json`, not cloud discovery. The builder forces freshness_required and freshness_retry_enabled to string true. The source generator keeps pisignage_dry_run=true. The reviewed production YAML sets it to Boolean false. Live defaults are **[NOT VERIFIED]**.

| Pipeline parameter | Type | Builder default expression |
|---|---|---|
| `freshness_override` | `Bool` | `False` |
| `freshness_override_reason` | `String` | `''` |
| `freshness_final_fallback_enabled` | `Bool` | `False` |
| `freshness_final_fallback_max_age_days` | `Int` | `2` |
| `stale_notice_enabled` | `Bool` | `True` |
| `pisignage_dry_run` | `Bool` | `True` |
| `pisignage_enabled` | `Bool` | `True` |
| `pisignage_base_url` | `String` | `target['BASE_URL']` |
| `pisignage_username` | `String` | `target['USERNAME']` |
| `pisignage_connection_id` | `String` | `target['CREDENTIAL_CONNECTION_ID']` |
| `pisignage_playlist` | `String` | `target['PLAYLIST_NAME']` |
| `pisignage_group` | `String` | `target['GROUP_NAME']` |
| `pisignage_group_id` | `String` | `target['GROUP_ID']` |
| `pisignage_players_json` | `String` | `target['EXPECTED_PLAYER_NAMES_JSON']` |
| `pisignage_slide_seconds` | `Int` | `20` |
| `pisignage_max_age_hours` | `Int` | `12` |
| `pisignage_deploy_group` | `Bool` | `target.get('DEPLOY_GROUP', True)` |
| `pisignage_allowed_group_ids_json` | `String` | `target.get('ALLOWED_PLAYLIST_GROUP_IDS_JSON', '[]')` |
| `pisignage_state_files_path` | `String` | `target.get('STATE_FILES_PATH', 'Files/TV-Display')` |
| `pisignage_cleanup_enabled` | `Bool` | `True` |
| `pisignage_cleanup_keep_batches` | `Int` | `2` |
| `pisignage_cleanup_max_delete_files` | `Int` | `50` |
| `failure_watchdog_email` | `String` | `'watchdog@example.invalid'` |
| `failure_owner_email` | `String` | `'owner@example.invalid'` |

## Explicit environment mapping

Sources include [pisignage-targets.json](../../fabric/pisignage-targets.json), [TV-only YAML](../../fabric/azure-devops/tv-display.parameters.yml), [controller profiles](../../fabric/build_crm_morning_controller.py). Resolve each ID in the corresponding workspace. The example host and addresses are deliberately unusable.

| Resource | Dev/test | Production |
|---|---|---|
| Workspace | [environment-specific ID] | [environment-specific ID] |
| LH_TV_Display | [environment-specific ID] | [environment-specific ID] |
| Report config | Files/TV-Display/config/reports.test.json | Files/TV-Display/config/reports.prod.json |
| TV pipeline | [environment-specific ID] | [environment-specific ID] |
| Export notebook | [environment-specific ID] (historical receipt) | [environment-specific ID] (YAML) |
| Delivery notebook | Confirm actual dev activity. [NOT VERIFIED] | [environment-specific ID] (YAML) |
| API credential connection | [environment-specific ID] | [environment-specific ID] |
| API base | https://tenant.example.invalid/api | same |
| Playlist | Example-Staging | Example-Operations |
| Group / expected player | Example-Group / ExamplePlayer | same |
| Group ID | [group ID] | same |
| Group deployment | false. Pilot must be unassigned | true |
| Allowed additional playlist consumers | [] | profile explicitly permits target and [group ID] |
| PL_Email | [environment-specific ID] (YAML source replacement) | [environment-specific ID] |
| InvokePipeline connection | actual dev reference [NOT VERIFIED] | [environment-specific ID] (YAML) |
| Gallery pipeline | [environment-specific ID] | [environment-specific ID] |

Use the approved report configuration for environment-specific IDs. Full current report/page mapping is private OneLake configuration and **[NOT VERIFIED]** in this scan. Do not regenerate it from example filenames.

Dev TV intentionally reuses those production models. Never globally replace their workspace IDs as if they were accidental dev references.

## Release mechanics and identity

`environment=prod` does not replace literal GUIDs. `pisignage_promotion.map_notebook` applies an allowed mapping to a frozen hash and resets standalone dry-run/run IDs. `validate_production_mapping` checks notebook, pipeline, config, report/model IDs and forbidden dev references. The TV-only YAML additionally maps the notebook activities, lakehouse/workspace, credential refs, roster, group, alerts and cleanup parameters. Review target sections before applying. Report config JSON needs its own explicit mapping/transfer.

[deploy-tv-display.py](../../fabric/azure-devops/deploy-tv-display.py) discovers exactly three Git-format Fabric items from .platform metadata, stages them, applies pinned fabric-cicd 1.5.0 mappings, validates accepted hashes, and publishes only when --publish is explicitly selected. [deploy-tv-display.yml](../../fabric/azure-devops/deploy-tv-display.yml) has trigger:none and pr:none, uses the existing sensitive variable group, and requires the prod environment for publication. This checkout contains portable artifacts, not all expected Git-format .platform item trees or the private acceptance JSON. It is not a ready-to-run cloud checkout. Historical docs say Azure validation passed but duplicate publication was canceled. Successful current Azure publication and approvals are **[NOT VERIFIED]**. Do not run a broad SQL deployment to publish TV items.

Export `auth_mode=notebook` uses `notebookutils.credentials.getToken("pbi")`. Tenant/client/Key Vault parameters are unused in that branch. The optional service_principal branch does use MSAL and existing Key Vault references. This handover introduces no Key Vault requirement and does not recommend switching branches without separate approval. OneLake uses notebook filesystem access. Deployment locks use a storage token. piSignage uses `connections.getCredential` with the existing approved username/password reference. Never print its returned credential data.

Fabric-DevOps-SP deployment credentials in Azure do not prove the runtime export uses that identity. Actual notebook connection bindings, schedule owners, token/API eligibility, model Read+Build/export permissions and OneLake read/write access must be inspected separately. Existing Workspace Identity/SP 403 investigations are historical, not proof of readiness today.

## Which defaults win in production?

The [Fabric promotion helper](../../fabric/promote_frozen_tv_release.py) lines 54–103 retains target notebook metadata, prior authentication settings and mapped storage, signage and alert defaults. It resets standalone delivery to dry run with empty run IDs. It serializes array/object defaults declared as String. The daily pipeline overrides below are explicit in its daily dictionary. The [controller](../../fabric/crm_morning_controller.py) applies additional per-run settings. The installed version and schedule overrides remain **[NOT VERIFIED]**.

| Setting | Fabric promotion helper | Controller launch | Isolated export-only test |
|---|---|---|---|
| mode | export | Inherited | export |
| refresh_models_before_export | String true | String true | String false |
| freshness_required / freshness_retry_enabled | Both String true | Forces required true, inherits retry | Both String true |
| freshness_override / reason | false / empty | Forces false | false / empty |
| freshness_final_fallback_enabled / max age | true / 2 | Forces false | false |
| stale_notice_enabled | true | Inherited | false |
| pisignage_dry_run | false | Inherited | true |
| pisignage_enabled | Target setting | Forced false for validation scope | false |

The manual launcher passes RUN_MODE=manual. It defaults to EXECUTE=false, REQUEST_ID empty, MAX_WAIT_SECONDS=600 (0–3600), DYNAMICS_REQUIRED=false and VALIDATION_ONLY=false. Its single activity has no retries and an eight-hour timeout. The standalone controller notebook defaults to scheduled mode. Interactive scheduled mode previews. A background scheduled invocation can execute despite the default EXECUTE=false. Inspect the launch context before using it. See [launcher code](../../fabric/build_crm_morning_controller.py) and Controller.run.

The controller reads latest.json in the selected export root, verifies its paths and compares the manifest pipelineRunId with the exact TV child ID. If another export advanced that pointer, stop and reconcile the intended batch. The delivery activity itself gets runId directly from the export exit value.
