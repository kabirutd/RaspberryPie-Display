"""Strict scheduled/manual CRM → TV → gallery orchestration.

Dependencies are injected so gates, provenance, and submission failure handling
can be tested without launching Fabric jobs or changing a warehouse.
"""
from datetime import datetime, time, timedelta, timezone
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

CENTRAL = ZoneInfo('America/Chicago')
TERMINAL = {'Completed', 'Failed', 'Cancelled', 'Canceled', 'Deduped'}
MARKERS = {'sap': 'Publish_Batch', 'crm_sap': 'Publish_Batch', 'silver': 'Call Notebook RefreshMaterializedViews',
           'gold': 'Verify_CRM_Publication', 'tv': 'Export_Report_Images_To_OneLake'}


class ControllerError(RuntimeError):
    pass


def boolean(value):
    if type(value) is bool:
        return value
    if isinstance(value, str) and value.lower() in ('true', 'false'):
        return value.lower() == 'true'
    raise ControllerError('Use Boolean true or false')


def local_start(job):
    stamp = datetime.fromisoformat(job['startTimeUtc'].replace('Z', '+00:00'))
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(CENTRAL)


def active(job):
    return job['status'] not in TERMINAL


def require(condition, message):
    if not condition:
        raise ControllerError(message)


def verified(api, key, job):
    require(job['status'] == 'Completed', f'{key}: run {job["id"]} is {job["status"]}')
    marker = MARKERS.get(key)
    if marker:
        require(any(a['activityName'] == marker and a['status'] == 'Succeeded'
                    for a in api.activities(key, job)), f'{key}: missing successful {marker}')


def readiness(api, day, *, require_scheduled_silver=True, dynamics_required=True,
              crm_sap_key='sap'):
    """Verify exact latest eligible runs; scheduled mode also requires 6 AM Silver."""
    evidence, blockers, advisories, fatal = {}, [], [], False
    sources = [('sap', time(4, 45)), ('silver', time(6))]
    if crm_sap_key != 'sap':
        require(crm_sap_key == 'crm_sap', 'Unknown CRM SAP mapping')
        sources.append(('crm_sap', time(4, 45)))
    for key, minimum in sources:
        required = key == 'sap' or dynamics_required
        issues = blockers if required else advisories
        try:
            rows = api.jobs(key)
        except ControllerError as exc:
            issues.append(key + ': readiness could not be verified: ' + str(exc))
            fatal = fatal or required
            continue
        if any(active(j) for j in rows):
            issues.append(key + ': an upstream run is active')
            continue
        eligible = sorted([j for j in rows if local_start(j).date() == day
                           and local_start(j).time() >= minimum], key=local_start, reverse=True)
        if not eligible:
            issues.append(key + ': no eligible same-day run')
            continue
        try:
            verified(api, key, eligible[0])
            evidence[key] = eligible[0]['id']
            if key == 'silver' and require_scheduled_silver:
                early = [j for j in eligible if j['invokeType'] == 'Scheduled'
                         and local_start(j).hour == 6]
                require(bool(early), 'silver: scheduled 6 AM Central evidence is missing')
                verified(api, key, early[0])
                evidence['scheduledSilver'] = early[0]['id']
        except ControllerError as exc:
            issues.append(str(exc))
            fatal = fatal or required
    crm_ready = ('silver' in evidence and crm_sap_key in evidence
                 and (not require_scheduled_silver or 'scheduledSilver' in evidence))
    return dict(ready=not blockers, blockers=blockers, evidence=evidence, fatal=fatal,
                crmReady=crm_ready, advisories=advisories)


def verify_batch(manifest, marker, *, tv_run_id, day, export_environment,
                 model_workspace_id, model_ids):
    batch = manifest.get('runId', '')
    require(batch and marker.get('runId') == batch, 'TV batch identities differ')
    require(manifest.get('pipelineRunId') == tv_run_id, 'TV batch belongs to another pipeline run')
    require(manifest.get('environment') == export_environment, 'Wrong TV export environment')
    require(manifest.get('status') == marker.get('status') == 'Succeeded', 'Unsuccessful TV batch')
    require(bool(manifest.get('images')), 'TV image manifest is empty')
    refreshed = {r['datasetId'] for r in manifest.get('modelRefreshes', [])
                 if r.get('status') == 'Completed' and r.get('workspaceId') == model_workspace_id}
    require(set(model_ids) <= refreshed, 'Both approved model refreshes must complete')
    for phase in ('beforeExport', 'beforePublication'):
        checks = manifest.get('freshness', {}).get(phase)
        require(isinstance(checks, list) and bool(checks), 'Missing freshness: ' + phase)
        require(all(c.get('passed') is True and
                    c.get('dataDateCentral') == c.get('expectedDateCentral') == day.isoformat()
                    for c in checks), 'Stale or failed freshness: ' + phase)
    decision = manifest.get('freshnessValidation') or {}
    require(decision.get('mode') not in ('manual_override', 'final_stale_fallback')
            and decision.get('status') != 'PublishedWithStaleData', 'Warning batches are blocked')
    return batch


class Controller:
    def __init__(self, api, store, profile, *, clock, sleep, monotonic, context):
        self.api, self.store, self.profile = api, store, profile
        self.clock, self.sleep, self.monotonic, self.context = clock, sleep, monotonic, context

    def preflight(self, mode, day):
        blockers = []
        for key in ('gold', 'tv', 'gallery'):
            rows = self.api.jobs(key)
            if any(active(j) for j in rows):
                blockers.append(key + ': a child run is active')
            if mode == 'scheduled' and any(local_start(j).date() == day for j in rows):
                blockers.append(key + ': a same-day run already exists; use reviewed manual recovery')
            if any(s.get('enabled') for s in self.api.schedules(key)):
                blockers.append(key + ': standalone child schedule must be disabled for controller ownership')
        controller_jobs = [j for j in self.api.jobs('controller') if active(j)
                           and j.get('jobType') != 'RunNotebookInteractive']
        if mode == 'scheduled':
            if not (len(controller_jobs) == 1 and controller_jobs[0]['invokeType'] == 'Scheduled'
                    and local_start(controller_jobs[0]).date() == day):
                blockers.append('Expected one scheduled controller invocation')
        elif any(j.get('invokeType') == 'Scheduled' for j in controller_jobs):
            blockers.append('A scheduled controller is active')
        elif len(controller_jobs) > (0 if self.context.get('isForInteractive') else 1):
            blockers.append('Another background controller is active')
        return blockers

    def launch_and_wait(self, key, parameters, receipt, mode, day):
        require(self.clock().astimezone(CENTRAL).date() == day, 'Central business date changed')
        if mode == 'scheduled':
            require(time(7, 15) <= self.clock().astimezone(CENTRAL).time() < time(10),
                    'Outside scheduled new-launch window')
        require(not any(active(j) for target in ('gold', 'tv', 'gallery')
                        for j in self.api.jobs(target)), 'A conflicting child run is active')
        receipt['stages'][key] = dict(status='SubmissionStarting', parameters=parameters)
        self.store.save(receipt)
        # Mutating submissions are never automatically retried.
        job_id = self.api.submit(key, parameters)
        receipt['stages'][key].update(status='Accepted', jobId=job_id)
        self.store.save(receipt)
        deadline = self.monotonic() + 7200
        while self.monotonic() < deadline:
            self.sleep(30)
            job = self.api.job(key, job_id)
            require(job['id'] == job_id and job['itemId'] == self.profile['ids'][key],
                    'Child job identity mismatch')
            if not active(job):
                verified(self.api, key, job)
                receipt['stages'][key]['status'] = 'Completed'
                self.store.save(receipt)
                return job_id
        raise ControllerError(key + ': watch timed out; inspect accepted job before retry')

    def run(self, *, run_mode='scheduled', execute=False, request_id='', wait_seconds=600,
            dynamics_required=True):
        require(run_mode in ('scheduled', 'manual', 'plan'), 'Unknown RUN_MODE')
        execute = boolean(execute)
        dynamics_required = boolean(dynamics_required)
        require(type(wait_seconds) is int and 0 <= wait_seconds <= 3600, 'Wait must be 0–3600 seconds')
        now = self.clock().astimezone(CENTRAL)
        day = now.date()
        strict = dict(refresh_models_before_export='true', freshness_required='true',
                      freshness_override=False, freshness_final_fallback_enabled=False)
        overrides = self.profile.get('tvOverrides', {})
        require(all(k not in overrides or (type(overrides[k]) is type(v) and overrides[k] == v)
                    for k, v in strict.items()), 'Unsafe TV overrides')
        # An interactive default can NEVER inherit another active scheduled job.
        preview = run_mode == 'plan' or (run_mode == 'manual' and not execute) or (
            run_mode == 'scheduled' and bool(self.context.get('isForInteractive')))
        require_scheduled_silver = run_mode == 'scheduled'
        def source_gate():
            return readiness(self.api, day, require_scheduled_silver=require_scheduled_silver,
                             dynamics_required=dynamics_required,
                             crm_sap_key=self.profile.get('crmSapKey', 'sap'))
        gate = source_gate()
        conflicts = self.preflight('manual' if preview else run_mode, day)
        if preview:
            return dict(status='Ready' if gate['ready'] and not conflicts else 'Blocked',
                        execute=False, businessDateCentral=day.isoformat(),
                        readiness=gate, blockers=gate['blockers'] + conflicts,
                        advisories=gate['advisories'], dynamicsRequired=dynamics_required,
                        plannedStages=(['gold'] if gate['crmReady'] else []) + ['tv', 'gallery'])
        if run_mode == 'scheduled':
            require(time(7, 15) <= now.time() < time(9), 'Outside scheduled readiness window')
        require(not conflicts, '; '.join(conflicts))
        readiness_wait = (datetime.combine(day, time(9), CENTRAL) - now).total_seconds() if run_mode == 'scheduled' else wait_seconds
        until = self.monotonic() + max(0, readiness_wait)
        while not gate['ready']:
            require(not gate['fatal'], '; '.join(gate['blockers']))
            require(self.monotonic() < until, '; '.join(gate['blockers']))
            require(self.clock().astimezone(CENTRAL).date() == day, 'Central business date changed')
            if run_mode == 'scheduled':
                require(self.clock().astimezone(CENTRAL).hour < 9, 'Upstream readiness cutoff reached')
            self.sleep(min(60, max(0, until - self.monotonic())))
            gate = source_gate()
        request_id = str(UUID(request_id)) if request_id else str(uuid4())
        old = self.store.optional(request_id)
        if old:
            require(old.get('businessDateCentral') == day.isoformat(), 'Request belongs to another Central date')
            require(old.get('status') == 'Completed', 'Earlier request needs reconciliation; not a resume switch')
            return dict(status='AlreadyCompleted', requestId=request_id, batchId=old['batchId'])
        receipt = dict(requestId=request_id, mode=run_mode, environment=self.profile['environment'],
                       executionScope=self.profile.get('executionScope','Daily'),
                       businessDateCentral=day.isoformat(), status='Starting',
                       upstream=gate['evidence'], stages={},
                       upstreamWorkspaces={k:self.profile.get('sourceWorkspaces',{}).get(k,self.profile.get('workspaceId'))
                                           for k in gate['evidence']},
                       dynamicsRequired=dynamics_required, advisories=gate['advisories'],
                       silverEvidencePolicy='scheduled_6am_and_latest' if require_scheduled_silver
                       else 'exact_latest_same_day')
        lock = self.store.acquire(request_id)
        try:
            require(not self.preflight(run_mode, day), 'Preflight changed after lock acquisition')
            fresh_gate = source_gate()
            require(fresh_gate['ready'], '; '.join(fresh_gate['blockers']))
            receipt['upstream'] = fresh_gate['evidence']
            receipt['upstreamWorkspaces'] = {k:self.profile.get('sourceWorkspaces',{}).get(k,self.profile.get('workspaceId'))
                                             for k in fresh_gate['evidence']}
            receipt['advisories'] = fresh_gate['advisories']
            self.store.save(receipt)
            if fresh_gate['crmReady']:
                self.launch_and_wait('gold', {}, receipt, run_mode, day)
                receipt['otdDataStatus'] = 'CRMPublicationVerified'
            else:
                require(not dynamics_required, 'CRM sources are not ready')
                receipt['stages']['gold'] = dict(status='Skipped', reason='CRM sources not ready',
                                                sourceIssues=fresh_gate['advisories'])
                receipt['otdDataStatus'] = 'LatestAvailable'
            self.store.save(receipt)
            tv_parameters = dict(strict)
            tv_parameters.update(self.profile.get('tvOverrides', {}))
            require(tv_parameters['freshness_required'] == 'true' and
                    tv_parameters['refresh_models_before_export'] == 'true' and
                    tv_parameters['freshness_override'] is False and
                    tv_parameters['freshness_final_fallback_enabled'] is False, 'Unsafe TV overrides')
            tv_id = self.launch_and_wait('tv', tv_parameters, receipt, run_mode, day)
            manifest, marker = self.store.export_for(tv_id, receipt)
            batch = verify_batch(manifest, marker, tv_run_id=tv_id, day=day,
                                 export_environment=self.profile['exportEnvironment'],
                                 model_workspace_id=self.profile['modelWorkspaceId'],
                                 model_ids=self.profile['modelIds'])
            receipt.update(batchId=batch, imageCount=len(manifest['images']))
            self.store.save(receipt)
            gallery_parameters = dict(self.profile.get('galleryOverrides', {}))
            gallery_parameters.update(BATCH_ID=batch, RESOLVE_LATEST_BATCH=False, ALLOW_WARNING_BATCH=False)
            self.launch_and_wait('gallery', gallery_parameters, receipt, run_mode, day)
            receipt['status'] = 'Completed'
            self.store.save(receipt)
        except Exception as exc:
            attempted = any(s['status'] != 'Skipped' for s in receipt['stages'].values())
            receipt.update(status='NeedsReconciliation' if attempted else 'Blocked',
                           errorType=type(exc).__name__)
            self.store.save(receipt)
            if not attempted:
                self.store.release(lock)
            # Keep the marker after any attempted submission. Never expire/take over automatically.
            raise
        else:
            self.store.release(lock)
        return receipt
