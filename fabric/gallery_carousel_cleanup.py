"""Plan retirement of explicitly owned carousel PNGs. No I/O or deletion."""
import copy
import hashlib
import json
import re


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def filename(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,219}\.png', value):
        raise ValueError('Cleanup accepts exact PNG basenames only')
    return value


def folder(value):
    if (not isinstance(value, str) or value.startswith('/') or any(c in value for c in ('\\', '%', ':'))
            or any(p in ('', '.', '..') for p in value.split('/'))):
        raise ValueError('Invalid carousel folder')
    return value


def image_map(images):
    if not isinstance(images, list) or not 1 <= len(images) <= 200:
        raise ValueError('Invalid current image manifest')
    result = {}
    for image in images:
        name = filename(image['name'])
        if name.lower() in result or not re.fullmatch(r'[a-f0-9]{64}', image['sha256']):
            raise ValueError('Invalid or duplicated managed image')
        if type(image['bytes']) is not int or not 0 < image['bytes'] <= 50 * 1024 * 1024:
            raise ValueError('Invalid managed image size')
        result[name.lower()] = dict(name=name, sha256=image['sha256'], bytes=image['bytes'])
    return result


def target_policy(policy, folder_path):
    folder(folder_path)
    if int(policy.get('backupRetentionDays', 0)) < 30:
        raise ValueError('Retired-image backups must be retained for at least 30 days')
    target = policy.get('targets', {}).get(folder_path)
    if not target or not target.get('consumerId') or target.get('sharedUseReviewed') is not True:
        raise ValueError('Target ownership and shared-use review must be registered')
    return target


def empty_ledger(folder_path, consumer):
    return dict(schemaVersion=1, folderPath=folder_path, consumerId=consumer,
                generation=0, assets={}, history=[])


def plan_cleanup(publication, inventory, ledger, policy, *, folder_path):
    target = target_policy(policy, folder_path)
    if ledger.get('folderPath') != folder_path or ledger.get('consumerId') != target['consumerId']:
        raise ValueError('Ownership ledger belongs to another carousel')
    current = image_map(publication['carouselImages'])
    if publication.get('carouselImageCount') != len(current):
        raise ValueError('Publication image count mismatch')
    if not isinstance(inventory, list) or len(inventory) > 10000:
        raise ValueError('Invalid SharePoint inventory')
    present = {x['name'].lower() for x in inventory if x.get('type', '').lower() == 'file'}
    if not set(current) <= present:
        raise ValueError('Published images are missing from SharePoint')
    protected = {filename(n).lower() for n in target.get('protectedFiles', [])}
    for consumer, names in target.get('sharedConsumers', {}).items():
        if consumer != target['consumerId']:
            protected.update(filename(n).lower() for n in names)
    candidates, held, absent = [], [], []
    for key, asset in ledger.get('assets', {}).items():
        name = filename(asset['name'])
        if key != name.lower():
            raise ValueError('Invalid ownership ledger key')
        if key in current or asset.get('state') != 'active':
            continue
        if key not in present:
            absent.append(key)
        elif key in protected or asset.get('shared') is True or asset.get('owner') != target['consumerId']:
            held.append(dict(name=name, reason='SharedOrProtected'))
        else:
            candidates.append(image_map([asset])[key])
    limit = int(policy.get('maxDeletesPerRun', 20))
    if not 1 <= limit <= 200 or len(candidates) > limit:
        raise ValueError('Cleanup exceeds its configured retirement limit')
    return dict(schemaVersion=1, batchId=publication['batchId'], htmlSha256=publication['htmlSha256'],
        folderPath=folder_path, consumerId=target['consumerId'], currentImages=list(current.values()),
        candidates=candidates, held=held, alreadyAbsent=absent,
        ledgerHash=digest(ledger), policyHash=digest(policy),
        backupRetentionDays=int(policy['backupRetentionDays']))


def verify_backups(plan, observed, ledger, policy, *, delete_enabled):
    if type(delete_enabled) is not bool:
        raise ValueError('Delete control must be Boolean')
    if digest(ledger) != plan['ledgerHash'] or digest(policy) != plan['policyHash']:
        raise ValueError('Ownership or protection changed; rebuild cleanup plan')
    verified, changed = [], []
    for image in plan['candidates']:
        actual = observed.get(image['name'].lower())
        if actual == dict(sha256=image['sha256'], bytes=image['bytes']):
            verified.append(image)
        else:
            changed.append(dict(name=image['name'], reason='ContentChangedOutsideGallery'))
    return dict(verified=verified, changed=changed,
                deleteCandidates=verified if delete_enabled else [], deleteEnabled=delete_enabled)


def commit_cleanup(plan, checked, ledger, policy, inventory, *, run_id, now):
    if digest(ledger) != plan['ledgerHash'] or digest(policy) != plan['policyHash']:
        raise ValueError('Ownership or protection changed before commit')
    present = {x['name'].lower() for x in inventory if x.get('type', '').lower() == 'file'}
    current = image_map(plan['currentImages'])
    if not set(current) <= present:
        raise ValueError('Current carousel images disappeared')
    if not checked['deleteEnabled']:
        return ledger, dict(status='PreviewVerified', removed=0, wouldRemove=len(checked['verified']))
    if any(x['name'].lower() in present for x in checked['deleteCandidates']):
        raise ValueError('Retired image still exists after removal')
    result = copy.deepcopy(ledger)
    for key in plan['alreadyAbsent']:
        result['assets'][key]['state'] = 'absent'
    for image in checked['deleteCandidates']:
        result['assets'][image['name'].lower()].update(state='retired', recoveryRunId=run_id, retiredAtUtc=now)
    for image in checked['changed']:
        result['assets'][image['name'].lower()]['state'] = 'held-modified'
    for key, image in current.items():
        prior = result['assets'].get(key, {})
        result['assets'][key] = dict(image, state='active', owner=prior.get('owner', plan['consumerId']), batchId=plan['batchId'])
        if prior.get('shared') is True:
            result['assets'][key]['shared'] = True
    result['generation'] += 1
    result['history'] = ([dict(runId=run_id, batchId=plan['batchId'], htmlSha256=plan['htmlSha256'],
                             completedUtc=now, images=list(current.values()))] + result.get('history', []))[:2]
    return result, dict(status='CleanupCommitted', removed=len(checked['deleteCandidates']),
                        protected=len(plan['held']) + len(checked['changed']))
