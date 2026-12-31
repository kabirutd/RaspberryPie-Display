# piSignage API and deployment

> Public edition. Target names, account values and recipient labels are examples. Use the approved configuration for actual values and activity names.

[Runbook](12_TV_Display_PiSignage_API_Runbook.md) · [Recovery procedures](operations-and-troubleshooting.md)

Follow [NB_PiSignage_Deploy](../../fabric/NB_PiSignage_Deploy.ipynb) and its [builder](../../fabric/build_pisignage_deploy.py). The builder embeds [delivery helpers](../../fabric/pisignage_delivery.py), [cleanup](../../fabric/pisignage_cleanup.py) and [deployment runtime](../../fabric/pisignage_deploy.py). The entry point is run_deployment. The older PiSignageClient, make_plan and deliver functions in the helper module describe another path. The runtime imports read_batch, group_ids, fingerprint and DeliveryError from that module. Live code parity is **[NOT VERIFIED]**.

## What each mode does

| Settings | Effects |
|---|---|
| ENABLED=False | Returns Disabled before credential retrieval or source processing |
| ENABLED=True, DRY_RUN=True | Reads and validates source, signs in, reads playlist, group, players and consumers, writes a dry-run result in OneLake. Skips live asset inventory collision checks, uploads, group deployment, cleanup and lock acquisition |
| DRY_RUN=False, DEPLOY_GROUP=False | Test profile only. Can upload, replace the unassigned pilot playlist and run enabled cleanup |
| DRY_RUN=False, DEPLOY_GROUP=True | Can update assigned playlist and target group. Production requires this group flag even for preview. Cleanup is independently gated |

Use actual Booleans. A dry run can trigger a new-location login prompt and cannot prove upload permissions. The pipeline can also generate new exports or send failure alerts during a preview. See [typed parameters](parameters-and-environment-mappings.md).

## Authentication and endpoint inventory

The environment profile supplies the approved tenant API base URL. The generic notebook starts at `https://pisignage.com/api` with incomplete IDs. Validate the environment-specific host before obtaining credentials. The validator allows HTTPS piSignage hosts at /api and rejects explicit ports, userinfo, query and fragment.

After batch checks, the runtime retrieves the approved Fabric connection via `utils.connections.getCredential`, decodes credentialData, checks the username against the configured API account and requires the password. HostedApi starts a requests.Session, accepts a token at the top level or under data, then uses x-access-token for that session. No token persistence, renewal timer or unattended OTP handler appears here. A provider of otp or missing token stops delivery. Credential rotation and any recurring challenge require the account owner or support. Token lifetime, mailbox handling, MFA policy and current eligibility are **[NOT VERIFIED]**. Never print auth responses or credential values.

| Request relative to API base | Wrapper and purpose |
|---|---|
| POST /session | HostedApi constructor sends email field, password and getToken=true. Only permitted non-GET during dry run |
| GET /playlists/{encodedName} | target_snapshot reads the exact playlist. Delivery rechecks after upload and replacement. Cleanup reads full references |
| GET /groups/{encodedId} | Verify configured ID and name, assignment when deploying, schedule and read-back |
| GET /players?page={zeroBasedPage}&per_page=100 | Inventory up to 100 pages. Validate count and exact sorted member names, including offline players |
| GET /groups | Find every playlist consumer and inspect group references |
| GET /files | Live filename collision checks and cleanup inventory |
| POST /files | One multipart assets field per file with image/png. Require one returned registration row with the exact assigned name and byte count |
| POST /postupload | Register uploaded rows with categories containing the group name |
| GET /files/{encodedFilename} | Confirm registration by name, up to 12 attempts, five seconds apart. Selected temporary HTTP errors include 404, 429, 500, 502, 503 and 504 |
| POST /playlists/{encodedName} | Copy playlist metadata and replace assets, then GET and compare |
| POST /groups/{encodedId} | Deploy with preserved playlist rows. Cleanup can separately prune eligible stale references and redeploy |
| GET /playlists | Cleanup enumerates playlists and checks TV_OFF has empty assets |
| DELETE /files/{encodedFilename} | Cleanup only, one verified unreferenced asset at a time |

HostedApi.call (257–295) disallows redirects, uses 90 seconds, checks HTTP 2xx and a JSON object, and requires success=true outside login. Get/post unwrap data. Upload uses call directly. A transport error can leave an uncertain result. Never automatically repeat a mutating request.

## Follow a batch through delivery

1. `read_batch` (delivery helper lines 157–198) prefers RUN_ID. Blank uses latest.json with canonical paths. Use an explicit ID for recovery. Require matching succeeded manifest and marker, environment, timezone-aware export timestamp, age from zero to MAX_SOURCE_AGE_HOURS (default 12), 1–200 images, unique names, canonical image paths, size, hash, PNG type and dimensions.
2. `validate_fresh_batch` checks the configured enabled set and provided report/workspace/page IDs. It compares supplied run IDs. Regular batches require the configured multiset of rules in both phases for today. Overrides and fallback carry extra evidence described in [freshness](export-and-freshness.md). A two-day data concession never extends the separate batch-age limit.
3. `target_snapshot` checks group identity, exact player roster, no label expansion, and allowed consumers. The production profile explicitly allows an additional consumer group. Only Example-Group is targeted for deployment, but other consumers can see a changed shared playlist. Confirm their current scope before a live push. Dev staging refuses any assigned pilot playlist.
4. `asset_filename` converts manifest exportedAtUtc to Chicago time. The result is `fabric-tv-<logical-stem-up-to-96-characters>-YYYYMMDD-HHMMSS.png`. OneLake logical names stay fixed. Duplicate or already registered filenames stop the run, including possible repeated clock times. Do not overwrite a collision.
5. `deliver_batch` uses ascending integer manifest order and lowercase name for ties. It sets duration from SLIDE_SECONDS (default 20), selected=true and isVideo=false. Replacement covers the entire assets list. A manually added slide can disappear. The [older reference](../NB_PiSignage_Deploy_Documentation-v2.html) shows dynamic MIME detection, live ordering, PREFERRED_SLIDE_ORDER and folder modification time. Those behaviors are absent from this runtime. The player-side JSON is managed by piSignage. The notebook does not upload a separate local playlist JSON.
6. After registration, recheck target and compare playlist fingerprint and group playlist rows to the initial snapshot. Read back the replaced assets. For group deployment, append unique new filenames if assets is a list, omit server-managed deployedAssets, set deploy=true and check schedule rows again. DeploymentAccepted or PlaylistAccepted records server acceptance. playerReceiptVerified remains false.

## Journals and safe cleanup

The target key is the first 24 hex characters of SHA-256 over API base, a vertical bar and playlist name. See SourceStore.lock, deliver_batch and run_deployment (181–249, 342–473).

| Root | Relative evidence |
|---|---|
| SOURCE_FILES_PATH | `delivery/checkpoints/<key>/<batch>.json` stores previous playlist/group, manifest fingerprint, pending writes and accepted assets |
| SOURCE_FILES_PATH | `delivery/results/<batch>.dry-run.json` or `.live.json` when the result write is reached |
| STATE_FILES_PATH | `delivery/locks/<key>` and `delivery/state/<key>/active.json` coordinate live delivery across isolated output folders |
| STATE_FILES_PATH under delivery/state/&lt;key&gt. | deployments/&lt;batch&gt;.json, recovery/&lt;batch&gt;/&lt;filename&gt;, cleanups/&lt;batch&gt;.json and optional recovery.json assetNames holds |

An atomic conditional OneLake create obtains a lock. Release uses the matching ETag. Exceptions inside the lock can retain it. A different active Deploying batch blocks the next delivery. Checkpoint states progress through Prepared, UploadPending, Uploaded, RegistrationPending, AssetsRegistered, PlaylistUpdatePending and optionally DeployPending. An accepted record with matching source fingerprint and current playlist assets returns PreviouslyAccepted. Other existing records require reconciliation. A successful repeat can still enter cleanup.

`register_batch` archives verified recovery bytes for accepted deliveries even when deletion is off. `plan_cleanup` keeps the current run and newest accepted batches by acceptedAtUtc (default two), holds, every playlist reference and other group references. Ownership requires accepted history for this API and playlist. Missing retained assets, label scope, uncertain audits, missing recovery evidence or too many candidates (default 50) block cleanup.

`cleanup_after_delivery` records inventory and the plan, verifies backup sizes and hashes, and may prune only the target group's stale references when deploying. It waits up to 13 reads five seconds apart for references to clear. Before each delete it takes a fresh snapshot and skips newly shared or absent files. It journals DeletePending, checks absence up to eight times, then checks retained files, playlists, schedules and other groups. An uncertain write requires manual reconciliation. Accepted delivery plus cleanup failure can fail the pipeline without undoing the accepted delivery.

[OneLake retention](../../fabric/retention_preview.py) separately previews completed source folders older than 30 days. It has no deletion implementation. Do not apply that period to piSignage assets or assume automatic purging of recovery PNGs.
