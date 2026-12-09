"""Preview scoped piSignage asset cleanup. Performs no API writes or deletions."""
import re
from datetime import datetime


def names(rows):
    result=set()
    for row in rows or []:
        value=row if isinstance(row,str) else row.get('filename') if isinstance(row,dict) else None
        if value:result.add(value)
    return result


def preview_asset_cleanup(records, playlists, groups, *, playlist_name, group_id, keep_batches=2):
    if type(keep_batches) is not int or not 2<=keep_batches<=30:
        raise ValueError('Keep at least the current and previous successful batch')
    target=next((g for g in groups if g.get('_id')==group_id),None)
    if target is None:raise ValueError('Target group is missing')
    if any(not isinstance(p.get('assets'),list) for p in playlists):
        raise ValueError('Full playlist asset references are required before cleanup')
    accepted={};recovery=set()
    for record in records:
        if record.get('previousPlaylist',{}).get('name')!=playlist_name or record.get('previousGroup',{}).get('_id')!=group_id:
            continue
        owned=names(record.get('newAssets'))
        if any(not re.fullmatch(r'fabric-tv-[A-Za-z0-9._-]+\.png',n) for n in owned):
            raise ValueError('A journal entry contains an unexpected asset filename')
        if record.get('status')!='DeploymentAccepted':recovery.update(owned);continue
        stamp=datetime.fromisoformat(record['acceptedAtUtc'].replace('Z','+00:00'))
        if stamp.tzinfo is None:raise ValueError('A checkpoint timestamp is missing its time zone')
        accepted[record['runId']]={'stamp':stamp,'files':owned}
    batches=sorted(accepted,key=lambda r:accepted[r]['stamp'],reverse=True)
    keep=batches[:keep_batches]
    protected_batches=set().union(*(accepted[r]['files'] for r in keep)) if keep else set()
    old=set().union(*(accepted[r]['files'] for r in batches[keep_batches:])) if len(batches)>keep_batches else set()
    playlist_refs=set().union(*(names(p['assets']) for p in playlists)) if playlists else set()
    other_group_refs=set().union(*(names(g.get('assets')) for g in groups if g.get('_id')!=group_id))
    blocked=protected_batches|recovery|playlist_refs|other_group_refs
    proposed=old-blocked
    target_refs=names(target.get('assets'))
    return {'mode':'preview','deletionEnabled':False,'playlistName':playlist_name,'groupId':group_id,
            'keptRunIds':keep,'knownSuccessfulBatchCount':len(batches),
            'eligibleNow':sorted(proposed-target_refs),
            'eligibleAfterTargetManifestPrune':sorted(proposed&target_refs),
            'targetManifestReferencesToRemove':sorted(proposed&target_refs),
            'protectedByReferencesOrRecovery':sorted(old&blocked),
            'unownedAssets':'Excluded; prefix alone is not ownership evidence',
            'requiresFreshReferenceCheckBeforeDeletion':True}
