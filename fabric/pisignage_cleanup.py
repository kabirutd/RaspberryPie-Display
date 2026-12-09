"""Recovery-backed, target-scoped cleanup after accepted delivery. No scheduler."""
import copy
import hashlib
import re
import time
from datetime import datetime, timezone
from urllib.parse import quote
from pisignage_delivery import DeliveryError, fingerprint

ACCEPTED = {'DeploymentAccepted', 'PlaylistAccepted'}


def prefix(key):
    return 'delivery/state/' + key


def register_batch(store, key, journal, images, p):
    if journal.get('status') not in ACCEPTED:
        raise DeliveryError('Only accepted delivery can enter cleanup history')
    path=prefix(key)+'/deployments/'+journal['runId']+'.json'
    existing=store.optional(path)
    if existing:
        if existing['sourceHash']!=journal['sourceHash'] or existing['newAssets']!=journal['newAssets']:
            raise DeliveryError('Cleanup history conflicts with accepted batch')
        return existing
    if len(images)!=len(journal['newAssets']):raise DeliveryError('Recovery image count mismatch')
    recovery=[]
    for image,asset in zip(images,journal['newAssets']):
        filename=asset['filename'];payload=image['payload']
        if not re.fullmatch(r'fabric-tv-[A-Za-z0-9._-]+\.png',filename):raise DeliveryError('Unowned filename')
        if hashlib.sha256(payload).hexdigest()!=image['sha256']:raise DeliveryError('Recovery source hash mismatch')
        target=prefix(key)+'/recovery/'+journal['runId']+'/'+filename
        store.put_bytes(target,payload)
        recovery.append({'filename':filename,'path':target,'sha256':image['sha256'],'bytes':len(payload)})
    result={**copy.deepcopy(journal),'playlistName':p['PLAYLIST_NAME'],'apiBase':p['BASE_URL'].rstrip('/'),
            'recoveryImages':recovery}
    store.write(path,result)
    return result


def snapshot(api):
    rows=api.get('/playlists');groups=api.get('/groups');inventory=api.get('/files')
    if not isinstance(rows,list) or not isinstance(groups,list) or not isinstance(inventory,dict):
        raise DeliveryError('Incomplete cleanup inventory')
    files=inventory.get('files')
    if not isinstance(files,list) or any(not isinstance(x,str) for x in files):raise DeliveryError('Invalid asset inventory')
    full=[]
    for row in rows:
        if row.get('name')=='TV_OFF':
            if row.get('assets')!=[]:raise DeliveryError('Unexpected TV_OFF references')
            full.append(row)
        else:
            item=api.get('/playlists/'+quote(row['name'],safe=''))
            if not isinstance(item,dict) or not isinstance(item.get('assets'),list):raise DeliveryError('Unreadable playlist references')
            full.append(item)
    if any(g.get('includeLabel') for g in groups):raise DeliveryError('Label-based asset scope requires review')
    return full,groups,set(files)


def hits(value, candidates):
    if isinstance(value,str):return {name for name in candidates if name.lower() in value.lower()}
    if isinstance(value,dict):return set().union(*(hits(v,candidates) for v in value.values())) if value else set()
    if isinstance(value,list):return set().union(*(hits(v,candidates) for v in value)) if value else set()
    return set()


def plan_cleanup(records, audits, recovery, rows, groups, files, p, current_run):
    accepted={}
    for record in records:
        if record.get('status') not in ACCEPTED or record.get('playlistName')!=p['PLAYLIST_NAME'] or record.get('apiBase')!=p['BASE_URL'].rstrip('/'):
            raise DeliveryError('Invalid target cleanup history')
        stamp=datetime.fromisoformat(record['acceptedAtUtc'].replace('Z','+00:00'))
        if stamp.tzinfo is None:raise DeliveryError('History timestamp is missing its zone')
        accepted[record['runId']]=(stamp,record)
    if current_run not in accepted:raise DeliveryError('Current accepted batch missing from cleanup history')
    if any(a.get('uncertain') for a in audits):raise DeliveryError('An uncertain cleanup needs reconciliation')
    keep=sorted(accepted,key=lambda x:(accepted[x][0],x),reverse=True)[:p['CLEANUP_KEEP_BATCHES']]
    keep=set(keep)|{current_run}
    protected=set(recovery.get('assetNames',[]))
    for run in keep:protected.update(x['filename'] for x in accepted[run][1]['newAssets'])
    owned={x['filename'] for _,r in accepted.values() for x in r['newAssets']}
    if any(not re.fullmatch(r'fabric-tv-[A-Za-z0-9._-]+\.png',n) for n in owned):raise DeliveryError('Unowned history asset')
    current=next((r for r in rows if r.get('name')==p['PLAYLIST_NAME']),None)
    if not current or current['assets']!=accepted[current_run][1]['newAssets']:raise DeliveryError('Current playlist changed before cleanup')
    protected.update(hits(rows,owned))
    target=next((g for g in groups if g.get('_id')==p['GROUP_ID']),None)
    if target is None or target.get('name')!=p['GROUP_NAME']:raise DeliveryError('Cleanup target group changed')
    for group in groups:
        examined=copy.deepcopy(group)
        if group['_id']==p['GROUP_ID'] and p['DEPLOY_GROUP']:
            examined.pop('assets',None);examined.pop('deployedAssets',None)
        protected.update(hits(examined,owned))
    candidates=(owned-protected)&files
    kept_files=set().union(*({x['filename'] for x in accepted[r][1]['newAssets']} for r in keep))
    if not kept_files.issubset(files):raise DeliveryError('A retained batch asset is missing; protect older recovery batches')
    recovery_images={x['filename']:x for _,r in accepted.values() for x in r.get('recoveryImages',[])}
    if not candidates.issubset(recovery_images):raise DeliveryError('A candidate has no recovery PNG')
    if len(candidates)>p.get('CLEANUP_MAX_DELETE_FILES',50):raise DeliveryError('Cleanup candidate limit exceeded')
    return {'candidates':sorted(candidates),'keepRunIds':sorted(keep),'keptAssetNames':sorted(kept_files),
        'protectedAssetNames':sorted(owned&protected),'alreadyAbsent':sorted(owned-files),
        'recoveryImages':{name:recovery_images[name] for name in candidates}}


def cleanup_after_delivery(api,store,key,run_id,p):
    if not p.get('CLEANUP_ENABLED'):return {'status':'Disabled'}
    if p.get('DRY_RUN'):return {'status':'DryRunSkipped'}
    base=prefix(key);path=base+'/cleanups/'+run_id+'.json'
    prior=store.optional(path)
    if prior and prior.get('status') in {'Completed','NoCandidates'}:
        return {'status':'AlreadyCompleted','deletedCount':len(prior.get('deleted',[]))}
    if prior and prior.get('uncertain'):
        return {'status':'Failed','requiresReconciliation':True,'phase':prior.get('failedPhase',prior.get('status')),
                'deletedCount':len(prior.get('deleted',[]))}
    audit={'status':'Preparing','runId':run_id,'deleted':[],'deletePending':None,'uncertain':False}
    phase='ReadOnly'
    try:
        records=store.records(base+'/deployments');audits=store.records(base+'/cleanups')
        recovery=store.optional(base+'/recovery.json') or {'assetNames':[]}
        rows,groups,files=snapshot(api)
        plan=plan_cleanup(records,audits,recovery,rows,groups,files,p,run_id)
        audit.update(plan=plan,playlistsBefore=rows,groupsBefore=groups,inventoryBefore=sorted(files))
        store.write(path,audit)
        if not plan['candidates']:
            audit['status']='NoCandidates';store.write(path,audit)
            return {'status':'NoCandidates','deletedCount':0,'keptRunIds':plan['keepRunIds'],
                    'protectedCount':len(plan['protectedAssetNames'])}
        for name,image in plan['recoveryImages'].items():
            payload=store.read_bytes(image['path'])
            if len(payload)!=image['bytes'] or hashlib.sha256(payload).hexdigest()!=image['sha256']:
                raise DeliveryError('Recovery PNG verification failed')
        candidates=set(plan['candidates'])
        if p['DEPLOY_GROUP']:
            target=next(g for g in groups if g['_id']==p['GROUP_ID'])
            if not isinstance(target.get('assets'),list) or any(not isinstance(x,str) for x in target['assets']):raise DeliveryError('Invalid group asset manifest')
            if hits(target,candidates):
                requested=copy.deepcopy(target)
                requested['assets']=[x for x in target['assets'] if x not in candidates]
                requested.pop('deployedAssets',None);requested['deploy']=True
                phase='GroupPrunePending';audit.update(status=phase,uncertain=True);store.write(path,audit)
                api.post('/groups/'+quote(p['GROUP_ID'],safe=''),requested)
                for attempt in range(13):
                    saved=api.get('/groups/'+quote(p['GROUP_ID'],safe=''))
                    if saved.get('assets')!=requested['assets'] or saved.get('playlists')!=target.get('playlists'):
                        raise DeliveryError('Cleanup group read-back mismatch')
                    if not hits(saved,candidates):break
                    if attempt==12:raise DeliveryError('Deployed group references have not cleared')
                    time.sleep(5)
                audit.update(status='GroupReferencesCleared',uncertain=False);store.write(path,audit)
        for name in plan['candidates']:
            latest_rows,latest_groups,latest_files=snapshot(api)
            if hits(latest_rows,{name}) or hits(latest_groups,{name}):
                audit.setdefault('skippedShared',[]).append(name);store.write(path,audit);continue
            if name not in latest_files:
                audit.setdefault('alreadyGone',[]).append(name);store.write(path,audit);continue
            phase='DeletePending';audit.update(status=phase,deletePending=name,uncertain=True);store.write(path,audit)
            api.call('DELETE','/files/'+quote(name,safe=''))
            for attempt in range(8):
                if name not in api.get('/files')['files']:break
                if attempt==7:raise DeliveryError('Delete outcome needs reconciliation; no automatic resubmission')
                time.sleep(1)
            audit['deleted'].append(name);audit.update(deletePending=None,uncertain=False,status='Deleting');store.write(path,audit)
        final_rows,final_groups,final_files=snapshot(api)
        if not set(plan['keptAssetNames']).issubset(final_files):raise DeliveryError('A retained batch asset is missing')
        if {x['name']:x['assets'] for x in final_rows}!={x['name']:x['assets'] for x in rows}:raise DeliveryError('Playlist changed during cleanup')
        if {g['_id']:g.get('playlists') for g in groups}!={g['_id']:g.get('playlists') for g in final_groups}:raise DeliveryError('Group schedule changed during cleanup')
        if {g['_id']:g.get('assets') for g in groups if g['_id']!=p['GROUP_ID']}!={g['_id']:g.get('assets') for g in final_groups if g['_id']!=p['GROUP_ID']}:
            raise DeliveryError('Another group manifest changed during cleanup')
        if files-final_files-set(plan['candidates']):raise DeliveryError('Asset inventory changed outside cleanup scope')
        audit.update(status='Completed',uncertain=False,completedAtUtc=datetime.now(timezone.utc).isoformat());store.write(path,audit)
        return {'status':'Completed','deletedCount':len(audit['deleted']),'skippedSharedCount':len(audit.get('skippedShared',[])),
                'keptRunIds':plan['keepRunIds'],'protectedCount':len(plan['protectedAssetNames'])}
    except Exception as error:
        audit.update(status='Failed',errorType=type(error).__name__,failedPhase=phase)
        # Preserve uncertain write state. Never repeat a DELETE or group POST automatically.
        store.write(path,audit)
        return {'status':'Failed','errorType':type(error).__name__,'phase':phase,
                'deletedCount':len(audit['deleted']),'requiresReconciliation':audit['uncertain']}
