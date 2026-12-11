"""Validated PNG delivery for NB_PiSignage_Deploy. No credentials in parameters."""
import copy
import hashlib
import json
import re
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

from pisignage_delivery import DeliveryError, fingerprint, group_ids, read_batch
from pisignage_cleanup import cleanup_after_delivery, register_batch

PARAMETERS = {
    'ENABLED': True, 'DRY_RUN': True, 'ENVIRONMENT': 'test',
    'SOURCE_WORKSPACE_ID': '', 'SOURCE_LAKEHOUSE_ID': '',
    'SOURCE_FILES_PATH': 'Files/TV-Display', 'RUN_ID': '', 'PIPELINE_RUN_ID': '',
    'REPORT_CONFIG_PATH': 'Files/TV-Display/config/reports.test.json',
    'BASE_URL': 'https://pisignage.com/api', 'USERNAME': 'vpcapi',
    'CREDENTIAL_CONNECTION_ID': '', 'PLAYLIST_NAME': '', 'GROUP_NAME': '',
    'GROUP_ID': '', 'EXPECTED_PLAYER_NAMES_JSON': '["VinsonPi02"]',
    'SLIDE_SECONDS': 20, 'MAX_SOURCE_AGE_HOURS': 12,
    'DEPLOY_GROUP': True, 'ALLOWED_PLAYLIST_GROUP_IDS_JSON': '[]',
    'STATE_FILES_PATH': 'Files/TV-Display', 'CLEANUP_ENABLED': False,
    'CLEANUP_KEEP_BATCHES': 2, 'CLEANUP_MAX_DELETE_FILES': 50,
    'FRESHNESS_OVERRIDE': False, 'FRESHNESS_OVERRIDE_REASON': '',
    'FRESHNESS_FINAL_FALLBACK_ENABLED': False, 'FRESHNESS_FINAL_FALLBACK_MAX_AGE_DAYS': 2,
}


def boolean(value):
    # Never interpret arbitrary strings as permission to perform live writes.
    if type(value) is bool:
        return value
    raise ValueError('DRY_RUN must be a Boolean, not a string')


def validate_parameters(values):
    p = {**PARAMETERS, **values}
    boolean(p['DRY_RUN'])
    for key in ('DEPLOY_GROUP', 'CLEANUP_ENABLED', 'FRESHNESS_OVERRIDE', 'FRESHNESS_FINAL_FALLBACK_ENABLED'):
        if type(p[key]) is not bool:
            raise ValueError(key + ' must be a Boolean')
    if p['ENVIRONMENT'] not in {'test', 'prod'}:
        raise ValueError('ENVIRONMENT must be test or prod')
    for key in ('SOURCE_WORKSPACE_ID', 'SOURCE_LAKEHOUSE_ID', 'CREDENTIAL_CONNECTION_ID'):
        if not re.fullmatch(r'[a-fA-F0-9-]{36}', p[key]):
            raise ValueError('Supply an explicit GUID for ' + key)
    for key in ('SOURCE_FILES_PATH', 'REPORT_CONFIG_PATH', 'STATE_FILES_PATH'):
        if not p[key].startswith('Files/') or any(x in p[key] for x in ('..', '\\', '?', '#')):
            raise ValueError('Unsafe relative OneLake path: ' + key)
    u = urlsplit(p['BASE_URL'])
    if (u.scheme != 'https' or not (u.hostname == 'pisignage.com' or
            (u.hostname or '').endswith('.pisignage.com')) or u.path.rstrip('/') != '/api'
            or u.username or u.password or u.query or u.fragment or u.port):
        raise ValueError('Use an approved HTTPS piSignage /api endpoint')
    if not all(p[k] for k in ('USERNAME', 'PLAYLIST_NAME', 'GROUP_NAME', 'GROUP_ID')):
        raise ValueError('Explicit API user, playlist and group name/ID are required')
    for key in ('EXPECTED_PLAYER_NAMES_JSON', 'ALLOWED_PLAYLIST_GROUP_IDS_JSON'):
        if not isinstance(p[key], str):
            raise ValueError(key + ' must be a JSON-encoded String, not an array')
    players = json.loads(p['EXPECTED_PLAYER_NAMES_JSON'])
    if not isinstance(players, list) or not players or not all(isinstance(x, str) and x for x in players):
        raise ValueError('Supply explicit expected player names')
    if len(players) != len(set(players)):
        raise ValueError('Duplicate expected players')
    allowed = json.loads(p['ALLOWED_PLAYLIST_GROUP_IDS_JSON'])
    if not isinstance(allowed, list) or any(not isinstance(x,str) or not x for x in allowed) or len(allowed)!=len(set(allowed)):
        raise ValueError('Invalid allowed playlist group IDs')
    if type(p['CLEANUP_KEEP_BATCHES']) is not int or not 2 <= p['CLEANUP_KEEP_BATCHES'] <= 30:
        raise ValueError('Keep at least two good batches')
    if type(p['CLEANUP_MAX_DELETE_FILES']) is not int or not 1 <= p['CLEANUP_MAX_DELETE_FILES'] <= 500:
        raise ValueError('Invalid cleanup deletion limit')
    if p['ENVIRONMENT']=='prod' and not p['DEPLOY_GROUP']:
        raise ValueError('Production must deploy its approved group')
    if type(p['SLIDE_SECONDS']) is not int or not 1 <= p['SLIDE_SECONDS'] <= 3600:
        raise ValueError('Invalid SLIDE_SECONDS')
    if not 0 < float(p['MAX_SOURCE_AGE_HOURS']) <= 24:
        raise ValueError('Source age must be at most 24 hours')
    if type(p['FRESHNESS_FINAL_FALLBACK_MAX_AGE_DAYS']) is not int or not 0 <= p['FRESHNESS_FINAL_FALLBACK_MAX_AGE_DAYS'] <= 2:
        raise ValueError('Final stale fallback permits at most two Central calendar days')
    return p


def validate_fresh_batch(manifest, report_config, p, now=None, read_json=None):
    today = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo('America/Chicago')).date().isoformat()
    if report_config.get('environment') != p['ENVIRONMENT']:
        raise DeliveryError('Report configuration environment mismatch')
    configured = [r['imageName'] for r in report_config['images'] if r.get('enabled', True)]
    actual = [r['imageName'] for r in manifest['images']]
    if len(actual) != len(configured) or set(actual) != set(configured):
        raise DeliveryError('Batch does not contain exactly the configured images')
    configured_rows = {r['imageName']: r for r in report_config['images'] if r.get('enabled', True)}
    for image in manifest['images']:
        expected = configured_rows[image['imageName']]
        if any(expected.get(key) and image.get(key) != expected[key]
               for key in ('reportId', 'workspaceId', 'pageId')):
            raise DeliveryError('Image report/page mapping does not match the configured source')
    if p['PIPELINE_RUN_ID'] and manifest.get('pipelineRunId') != p['PIPELINE_RUN_ID']:
        raise DeliveryError('Batch belongs to a different pipeline run')
    if p['RUN_ID'] and manifest['runId'] != p['RUN_ID']:
        raise DeliveryError('Batch ID mismatch')
    validation = manifest.get('freshnessValidation', {})
    if p.get('FRESHNESS_OVERRIDE', False):
        reason = str(p.get('FRESHNESS_OVERRIDE_REASON', '')).strip()
        if (not p['PIPELINE_RUN_ID'] or not p['RUN_ID'] or not 1 <= len(reason) <= 500 or
                validation.get('mode') != 'manual_override' or
                validation.get('status') != 'SkippedByExplicitOverride' or
                validation.get('manualRunVerified') is not True or
                validation.get('pipelineRunId') != p['PIPELINE_RUN_ID'] or
                validation.get('reason') != reason or
                validation.get('expectedDateCentral') != today):
            raise DeliveryError('Manual freshness override evidence is missing or does not match this run')
        return
    if validation.get('mode') == 'manual_override':
        raise DeliveryError('This batch requires the matching explicit manual freshness override')
    fallback = validation.get('mode') == 'final_stale_fallback'
    if fallback:
        try:
            moment = datetime.fromisoformat(validation['decisionAtUtc']).astimezone(ZoneInfo('America/Chicago'))
            hour, minute = map(int, validation['cutoffCentral'].split(':'))
            cutoff = moment.replace(hour=hour, minute=minute, second=0, microsecond=0)
            attempt = validation['retryAttempt']
            terminal = (type(attempt) is int and 1 <= attempt <= 4 and
                (attempt == 4 or moment + timedelta(seconds=validation['delaySeconds']) >= cutoff))
            if (not p.get('FRESHNESS_FINAL_FALLBACK_ENABLED') or not terminal or
                    validation.get('status') != 'PublishedWithStaleData' or
                    validation.get('pipelineRunId') != p['PIPELINE_RUN_ID'] or
                    not p['PIPELINE_RUN_ID'] or not p['RUN_ID'] or
                    validation.get('expectedDateCentral') != today or moment.date().isoformat() != today or
                    validation.get('maxDataAgeDays') != p['FRESHNESS_FINAL_FALLBACK_MAX_AGE_DAYS'] or
                    not read_json):
                raise ValueError()
            retry = read_json('freshness-retries/' + p['PIPELINE_RUN_ID'] + '.json')
            if (retry.get('status') != 'CompletedWithStaleData' or retry.get('batchId') != manifest['runId'] or
                    retry.get('businessDateCentral') != today or retry.get('attempt') != attempt or
                    retry.get('fallback') != validation):
                raise ValueError()
        except (KeyError, TypeError, ValueError):
            raise DeliveryError('Final stale fallback lacks matching terminal-attempt evidence') from None
    # Match nested watermarks and fallback names used by the export engine.
    from collections import Counter
    exported_reports = {r.get('reportId') for r in manifest['images']}
    exempt = report_config.get('freshnessExemptReports', [])
    exempt_ids = {r.get('reportId') for r in exempt}
    if (len(exempt_ids) != len(exempt) or not exempt_ids.issubset(exported_reports) or
            any(not r.get('reason') or not r.get('datasetId') or not r.get('datasetWorkspaceId') or
                any(image.get('workspaceId') != r.get('reportWorkspaceId') for image in manifest['images'] if image.get('reportId') == r['reportId']) for r in exempt)):
        raise DeliveryError('Invalid explicit freshness exemptions')
    rules = []
    for rule in report_config.get('freshnessChecks', []):
        if rule.get('reportId') not in exported_reports:
            continue
        for index, watermark in enumerate(rule.get('watermarks', [rule])):
            rules.append((rule.get('reportId'), rule.get('datasetId'),
                          str(watermark.get('name', f'watermark-{index+1}'))))
    if not rules:
        raise DeliveryError('Freshness configuration is missing')
    if exempt_ids.intersection({r[0] for r in rules}):
        raise DeliveryError('Freshness rules overlap explicit exemptions')
    if not exported_reports.issubset({r[0] for r in rules} | exempt_ids):
        raise DeliveryError('An exported report is missing freshness rules')
    for phase in ('beforeExport', 'beforePublication'):
        checks = manifest.get('freshness', {}).get(phase, [])
        observed = [(c.get('reportId'), c.get('datasetId'), c.get('checkName')) for c in checks]
        if (Counter(observed) != Counter(rules) or
                any((c.get('passed') is not True and not fallback) or c.get('expectedDateCentral') != today for c in checks)):
            raise DeliveryError('Today’s Central freshness evidence is missing or failed: ' + phase)
        if fallback:
            for check in checks:
                try:
                    age = (datetime.fromisoformat(today).date() - datetime.fromisoformat(check['dataDateCentral']).date()).days
                    if not 0 <= age <= p['FRESHNESS_FINAL_FALLBACK_MAX_AGE_DAYS']: raise ValueError()
                except (KeyError, TypeError, ValueError):
                    raise DeliveryError('Final stale fallback exceeds approved data age') from None


class SourceStore:
    def __init__(self, utils, p):
        self.utils, self.p = utils, p
        self.item_root = f"abfss://{p['SOURCE_WORKSPACE_ID']}@onelake.dfs.fabric.microsoft.com/{p['SOURCE_LAKEHOUSE_ID']}/"
        self.root = self.item_root + p['SOURCE_FILES_PATH'].rstrip('/')

    def read_json(self, path):
        return json.loads(self.read_bytes(path).decode('utf-8-sig'))

    def read_bytes(self, path):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'payload'
            if self.utils.fs.cp(self.root + '/' + path, target.as_uri(), False) is False:
                raise DeliveryError('Could not read OneLake artifact')
            if target.stat().st_size > 50 * 1024 * 1024:
                raise DeliveryError('Artifact exceeds 50 MiB')
            return target.read_bytes()

    def optional(self, path):
        return self.read_json(path) if self.utils.fs.exists(self.root + '/' + path) else None

    def write(self, path, value):
        self.utils.fs.mkdirs((self.root + '/' + path).rsplit('/', 1)[0])
        if self.utils.fs.put(self.root + '/' + path, json.dumps(value), True) is False:
            raise DeliveryError('Could not persist delivery checkpoint')

    def records(self, directory):
        if not self.utils.fs.exists(self.root + '/' + directory):
            return []
        return [self.read_json(directory+'/'+entry.name) for entry in self.utils.fs.ls(self.root+'/'+directory)
                if not entry.isDir and entry.name.endswith('.json')]

    def put_bytes(self, path, payload):
        self.utils.fs.mkdirs((self.root+'/'+path).rsplit('/',1)[0])
        with tempfile.TemporaryDirectory() as directory:
            f=Path(directory)/'payload';f.write_bytes(payload)
            if self.utils.fs.cp(f.as_uri(),self.root+'/'+path,False) is False:
                raise DeliveryError('Could not save cleanup recovery PNG')
        if hashlib.sha256(self.read_bytes(path)).digest()!=hashlib.sha256(payload).digest():
            raise DeliveryError('Cleanup recovery PNG verification failed')

    @contextmanager
    def lock(self, key):
        # Conditional ADLS create is atomic. No exists-then-write pseudo-lock.
        import requests
        folder = 'delivery/locks'
        self.utils.fs.mkdirs(self.root + '/' + folder)
        uri = ('https://onelake.dfs.fabric.microsoft.com/' + self.p['SOURCE_WORKSPACE_ID'] + '/' +
               self.p['SOURCE_LAKEHOUSE_ID'] + '/' + self.p['SOURCE_FILES_PATH'].rstrip('/') + '/' + folder + '/' + key)
        headers = {'Authorization': 'Bearer ' + self.utils.credentials.getToken('storage'),
                   'x-ms-version': '2021-06-08', 'If-None-Match': '*'}
        response = requests.put(uri, params={'resource': 'file'}, headers=headers, timeout=60, allow_redirects=False)
        if response.status_code != 201 or 'if-none-match' in response.headers.get('x-ms-rejected-headers', '').lower():
            raise DeliveryError('Exclusive delivery lock unavailable; reconcile before retrying')
        etag = response.headers.get('ETag')
        if not etag:
            raise DeliveryError('Lock ETag missing; reconcile before retrying')
        try:
            yield
        except Exception:
            # A failed or ambiguous mutation keeps the lock for manual reconciliation.
            raise
        else:
            release_headers = {k:v for k,v in headers.items() if k != 'If-None-Match'}
            release_headers['If-Match'] = etag
            release = requests.delete(uri, headers=release_headers, timeout=60, allow_redirects=False)
            if release.status_code not in (200, 202):
                raise DeliveryError('Delivery accepted, but lock release failed; inspect journal')


class ApiError(DeliveryError):
    def __init__(self, message, status):
        super().__init__(message)
        self.status = status


class HostedApi:
    def __init__(self, base, username, password, dry_run=True, session=None):
        import requests
        self.base, self.dry_run = base.rstrip('/'), dry_run
        self.session = session or requests.Session()
        data = self.call('POST', '/session', {'email':username, 'password':password, 'getToken':True}, login=True)
        token = data.get('token') or (data.get('data') or {}).get('token')
        if data.get('provider') == 'otp' or not isinstance(token, str) or not token:
            raise DeliveryError('piSignage authentication requires review; no token returned (possibly OTP)')
        self.session.headers.update({'x-access-token':token})

    def call(self, method, path, body=None, *, login=False, files=None):
        if not path.startswith('/') or path.startswith('//'):
            raise ValueError('Invalid API path')
        if self.dry_run and method != 'GET' and not (login and path == '/session'):
            raise DeliveryError('DRY_RUN prohibits piSignage writes')
        try:
            r = self.session.request(method, self.base + path, json=body, files=files,
                                     timeout=90, allow_redirects=False)
        except Exception:
            raise DeliveryError('piSignage request outcome uncertain; inspect private checkpoint') from None
        if not 200 <= r.status_code < 300:
            raise ApiError(f'piSignage {method} failed: HTTP {r.status_code}', r.status_code)
        try:
            data = r.json()
        except ValueError:
            raise DeliveryError('piSignage returned invalid JSON') from None
        # SessionInfo has token/userInfo, unlike the success/data envelope used by other APIs.
        if (not isinstance(data, dict) or data.get('success') is False or
                (not login and data.get('success') is not True)):
            raise DeliveryError('piSignage did not confirm success')
        return data

    def get(self, path):
        return self.call('GET', path).get('data')

    def post(self, path, body):
        return self.call('POST', path, body).get('data')


def target_snapshot(api, p):
    playlist = api.get('/playlists/' + quote(p['PLAYLIST_NAME'], safe=''))
    group = api.get('/groups/' + quote(p['GROUP_ID'], safe=''))
    if not isinstance(playlist, dict) or playlist.get('name') != p['PLAYLIST_NAME'] or not isinstance(playlist.get('assets'), list):
        raise DeliveryError('Playlist name or response mismatch')
    if not isinstance(group, dict) or group.get('_id') != p['GROUP_ID'] or group.get('name') != p['GROUP_NAME']:
        raise DeliveryError('Group identity mismatch')
    if p.get('DEPLOY_GROUP',True) and not any(x.get('name') == p['PLAYLIST_NAME'] for x in group.get('playlists', [])):
        raise DeliveryError('Playlist is not assigned to the configured group')
    if group.get('includeLabel'):
        raise DeliveryError('Label-based group expansion needs review')
    players = []
    for page in range(100):
        data = api.get(f'/players?page={page}&per_page=100')
        if not isinstance(data, dict) or not isinstance(data.get('objects'), list):
            raise DeliveryError('Invalid player inventory')
        players.extend(data['objects'])
        if page + 1 >= max(int(data['pages']), 1):
            if len(players) != int(data['count']):
                raise DeliveryError('Incomplete player inventory')
            break
    else:
        raise DeliveryError('Player inventory too large')
    members = [x for x in players if p['GROUP_ID'] in group_ids(x)]
    if sorted(x.get('name') for x in members) != sorted(json.loads(p['EXPECTED_PLAYER_NAMES_JSON'])):
        raise DeliveryError('Group membership differs from the approved players')
    groups = api.get('/groups')
    if not isinstance(groups,list):raise DeliveryError('Invalid group inventory')
    consumers={g['_id'] for g in groups if any(x.get('name')==p['PLAYLIST_NAME'] for x in g.get('playlists',[]))}
    if not p.get('DEPLOY_GROUP',True):
        if consumers:raise DeliveryError('Dev staging playlist must be unassigned to every group')
    elif consumers - ({p['GROUP_ID']} | set(json.loads(p.get('ALLOWED_PLAYLIST_GROUP_IDS_JSON','[]')))):
        raise DeliveryError('Playlist has an unapproved consumer group')
    return playlist, group, members


def asset_filename(manifest, image):
    stamp = datetime.fromisoformat(manifest['exportedAtUtc'].replace('Z', '+00:00'))
    if stamp.tzinfo is None:
        raise DeliveryError('Batch timestamp must include its time zone')
    central_stamp = stamp.astimezone(ZoneInfo('America/Chicago')).strftime('%Y%m%d-%H%M%S')
    logical_name = Path(image['imageName']).stem[:96]
    return f"fabric-tv-{logical_name}-{central_stamp}.png"


def deliver_batch(api, store, manifest, images, p, *, acquire_lock=True):
    playlist, group, members = target_snapshot(api, p)
    result = {'status':'DryRunPassed', 'runId':manifest['runId'], 'imageCount':len(images),
              'environment':p['ENVIRONMENT'], 'slideSeconds':p['SLIDE_SECONDS'],
              'groupName':p['GROUP_NAME'], 'playlistName':p['PLAYLIST_NAME'],
              'piSignageMutationsPerformed':False, 'playerReceiptVerified':False,
              'playersOnline':{x['name']:bool(x.get('isConnected')) for x in members}}
    if p['DRY_RUN']:
        return result
    key = hashlib.sha256((api.base + '|' + p['PLAYLIST_NAME']).encode()).hexdigest()[:24]
    path = 'delivery/checkpoints/' + key + '/' + manifest['runId'] + '.json'
    from contextlib import nullcontext
    with store.lock(key) if acquire_lock else nullcontext():
        record = store.optional(path)
        if record:
            if (record.get('status') in {'DeploymentAccepted','PlaylistAccepted'} and playlist['assets'] == record.get('newAssets')
                    and record.get('sourceHash') == fingerprint(manifest)):
                return {**result, 'status':'PreviouslyAccepted'}
            raise DeliveryError('Previous attempt needs reconciliation; no automatic repeat of writes')
        filenames = [asset_filename(manifest, image) for image in images]
        inventory = api.get('/files')
        existing = inventory.get('files') if isinstance(inventory, dict) else None
        if not isinstance(existing, list) or any(not isinstance(name, str) for name in existing):
            raise DeliveryError('Cannot verify existing asset names; playlist preserved')
        if len(set(filenames)) != len(filenames) or set(filenames).intersection(existing):
            raise DeliveryError('Asset filename collision; generate a new batch before delivery')
        record = {'status':'Prepared', 'sourceHash':fingerprint(manifest), 'previousPlaylist':playlist,
                  'previousGroup':group, 'runId':manifest['runId'], 'newAssets':[]}
        store.write(path, record)
        uploaded = []
        for image in images:
            filename = asset_filename(manifest, image)
            record.update(status='UploadPending', pendingFilename=filename)
            store.write(path, record)
            data = api.call('POST', '/files', files={'assets':(filename, image['payload'], 'image/png')})
            records = data.get('data')
            if not isinstance(records, list) or len(records) != 1:
                raise DeliveryError('Unexpected upload registration response')
            assigned = records[0].get('name') or records[0].get('filename')
            if assigned != filename or not re.fullmatch(r'[A-Za-z0-9._-]+\.png', assigned):
                raise DeliveryError('Unexpected assigned asset name')
            if int(records[0].get('size', -1)) != len(image['payload']):
                raise DeliveryError('Upload size mismatch')
            uploaded.extend(records)
            record['newAssets'].append({'filename':assigned, 'duration':p['SLIDE_SECONDS'], 'selected':True, 'isVideo':False})
            record['status'] = 'Uploaded';store.write(path, record)
        record['status'] = 'RegistrationPending';store.write(path, record)
        api.post('/postupload', {'files':uploaded, 'categories':[p['GROUP_NAME']]})
        for asset in record['newAssets']:
            for attempt in range(12):
                try:
                    metadata = api.get('/files/' + quote(asset['filename'], safe=''))
                except ApiError as error:
                    if error.status not in {404,429,500,502,503,504} or attempt == 11:
                        raise
                    metadata = None
                if isinstance(metadata, dict) and metadata.get('name') == asset['filename']:
                    break
                if attempt == 11:
                    raise DeliveryError('Uploaded asset registration was not confirmed; playlist preserved')
                time.sleep(5)
        record['status'] = 'AssetsRegistered';store.write(path, record)
        current_playlist, current_group, _ = target_snapshot(api, p)
        if fingerprint(current_playlist) != fingerprint(playlist) or current_group.get('playlists') != group.get('playlists'):
            raise DeliveryError('Playlist or group schedule changed during upload')
        replacement = copy.deepcopy(playlist);replacement['assets'] = record['newAssets']
        record['status'] = 'PlaylistUpdatePending';store.write(path, record)
        api.post('/playlists/' + quote(p['PLAYLIST_NAME'], safe=''), replacement)
        saved = api.get('/playlists/' + quote(p['PLAYLIST_NAME'], safe=''))
        if saved.get('assets') != replacement['assets']:
            raise DeliveryError('Playlist read-back mismatch; deployment held')
        if p.get('DEPLOY_GROUP',True):
            deployment = copy.deepcopy(current_group)
            if isinstance(deployment.get('assets'), list):
                deployment['assets'] = list(dict.fromkeys(deployment['assets'] + [a['filename'] for a in record['newAssets']]))
            deployment.pop('deployedAssets',None)
            deployment['deploy'] = True
            record['status'] = 'DeployPending';store.write(path, record)
            api.post('/groups/' + quote(p['GROUP_ID'], safe=''), deployment)
            saved_group = api.get('/groups/' + quote(p['GROUP_ID'], safe=''))
            if saved_group.get('playlists') != group.get('playlists'):
                raise DeliveryError('Group schedule read-back mismatch; inspect private backup')
        record.update(status='DeploymentAccepted' if p.get('DEPLOY_GROUP',True) else 'PlaylistAccepted', acceptedAtUtc=datetime.now(timezone.utc).isoformat())
        store.write(path, record)
    return {**result, 'status':record['status'], 'piSignageMutationsPerformed':True,
            'groupDeploymentRequested':p.get('DEPLOY_GROUP',True)}


def run_deployment(utils, values):
    if type(values.get('ENABLED', True)) is not bool:
        raise ValueError('ENABLED must be a Boolean')
    if not values.get('ENABLED', True):
        return {'status':'Disabled', 'piSignageMutationsPerformed':False}
    p = validate_parameters(values)
    store = SourceStore(utils, p)
    manifest, images = read_batch(store, p['RUN_ID'], environment=p['ENVIRONMENT'], max_age_hours=float(p['MAX_SOURCE_AGE_HOURS']))
    config_path = store.item_root + p['REPORT_CONFIG_PATH']
    with tempfile.TemporaryDirectory() as directory:
        f = Path(directory)/'config.json';utils.fs.cp(config_path, f.as_uri(), False)
        config = json.loads(f.read_text(encoding='utf-8-sig'))
    validate_fresh_batch(manifest, config, p, read_json=store.read_json)
    connection = utils.connections.getCredential(p['CREDENTIAL_CONNECTION_ID'])
    credential = connection['credential']
    credential = json.loads(credential) if isinstance(credential, str) else credential
    fields = {x['name'].lower():x['value'] for x in credential['credentialData']}
    if fields.get('username') != p['USERNAME'] or not fields.get('password'):
        raise DeliveryError('Connection username/password does not match the configured API account')
    api = HostedApi(p['BASE_URL'], p['USERNAME'], fields['password'], p['DRY_RUN'])
    if p['DRY_RUN']:
        result=deliver_batch(api,store,manifest,images,p)
        result['cleanup']={'status':'DryRunSkipped'}
    else:
        state=SourceStore(utils,{**p,'SOURCE_FILES_PATH':p['STATE_FILES_PATH']})
        key=hashlib.sha256((api.base+'|'+p['PLAYLIST_NAME']).encode()).hexdigest()[:24]
        with state.lock(key):
            active_path='delivery/state/'+key+'/active.json'
            active=state.optional(active_path)
            if active and active.get('status')=='Deploying' and active.get('runId')!=manifest['runId']:
                raise DeliveryError('An incomplete delivery requires reconciliation before another deployment')
            state.write(active_path,{'status':'Deploying','runId':manifest['runId']})
            result=deliver_batch(api,store,manifest,images,p,acquire_lock=False)
            state.write(active_path,{'status':'Accepted','runId':manifest['runId']})
            try:
                journal=store.read_json('delivery/checkpoints/'+key+'/'+manifest['runId']+'.json')
                register_batch(state,key,journal,images,p)
                result['cleanup']=cleanup_after_delivery(api,state,key,manifest['runId'],p)
            except Exception as error:
                result['cleanup']={'status':'Failed','errorType':type(error).__name__}
    store.write('delivery/results/' + manifest['runId'] + ('.dry-run.json' if p['DRY_RUN'] else '.live.json'), result)
    if result.get('cleanup',{}).get('status')=='Failed':
        raise DeliveryError('Delivery accepted; cleanup failed. Inspect private cleanup audit; uploads must not be repeated.')
    return result
