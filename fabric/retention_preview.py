"""Conservative preview of 30-day image-batch retention. No deletion operations.

Only direct, completed runs are candidates. Any journal reference is protected until
its recovery requirement is reviewed. A missing latest pointer fails closed.
"""
import re
from datetime import datetime, timedelta, timezone


def preview_retention(store, *, retention_days=30, protected_run_ids=(), now=None):
    if type(retention_days) is not int or not 1 <= retention_days <= 3650:
        raise ValueError('retention_days must be an integer from 1 to 3650')
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError('Use a timezone-aware clock')
    latest = store.read_json('latest.json')
    latest_id = latest.get('runId')
    if not isinstance(latest_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', latest_id):
        raise ValueError('A valid latest batch is required before planning cleanup')
    protected = set(protected_run_ids) | {latest_id}
    cutoff = now - timedelta(days=retention_days)
    result = {'mode':'preview','deletionEnabled':False,'retentionDays':retention_days,
              'cutoffUtc':cutoff.astimezone(timezone.utc).isoformat(),
              'protectedRunIds':sorted(protected),'candidates':[],'retained':[]}
    for run_id in sorted(set(store.list_runs())):
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}',run_id):
            result['retained'].append({'runId':run_id,'reason':'unsafe or unexpected folder name'});continue
        reason = ''
        if run_id in protected:
            reason = 'latest, last-good, active, or journal-referenced batch'
        else:
            try:
                manifest=store.read_json('runs/'+run_id+'/manifest.json')
                success=store.read_json('runs/'+run_id+'/_SUCCESS.json')
                stamp=datetime.fromisoformat(manifest['exportedAtUtc'].replace('Z','+00:00'))
                if any(x.get('status')!='Succeeded' or x.get('runId')!=run_id for x in (manifest,success)):
                    reason='not a verified completed batch'
                elif stamp.tzinfo is None or stamp>now:
                    reason='invalid or future completion timestamp'
                elif stamp>=cutoff:
                    reason='within retention window'
            except Exception:
                reason='incomplete, unreadable, or unverified batch'
        row={'runId':run_id,'relativePath':'runs/'+run_id}
        if reason:result['retained'].append({**row,'reason':reason})
        else:result['candidates'].append(row)
    return result


def preview_onelake_retention(utils, workspace_id, lakehouse_id, files_path='Files/TV-Display', *, retention_days=30, now=None):
    from pisignage_deploy import SourceStore
    for value in (workspace_id,lakehouse_id):
        if not re.fullmatch(r'[a-fA-F0-9-]{36}',value):raise ValueError('Explicit workspace/lakehouse GUIDs required')
    if not files_path.startswith('Files/') or any(s in files_path for s in ('..','\\','?','#')):
        raise ValueError('Unsafe source path')
    class Store(SourceStore):
        def list_runs(self):
            return [x.name.rstrip('/') for x in utils.fs.ls(self.root+'/runs') if x.isDir]
    store=Store(utils,{'SOURCE_WORKSPACE_ID':workspace_id,'SOURCE_LAKEHOUSE_ID':lakehouse_id,'SOURCE_FILES_PATH':files_path})
    protected=set()
    journals=store.root+'/delivery/checkpoints'
    if utils.fs.exists(journals):
        for folder in utils.fs.ls(journals):
            if not folder.isDir:continue
            for entry in utils.fs.ls(folder.path):
                if entry.isDir or not entry.name.endswith('.json'):continue
                # If a recovery record cannot be read, stop rather than miss a reference.
                relative=entry.path.removeprefix(store.root+'/')
                if relative==entry.path:raise ValueError('Journal path is outside the selected root')
                record=store.read_json(relative)
                run_id=record.get('runId')
                if run_id:protected.add(run_id)
    return preview_retention(store,retention_days=retention_days,protected_run_ids=protected,now=now)
