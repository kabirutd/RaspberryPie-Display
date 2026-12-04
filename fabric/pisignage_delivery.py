"""Direct piSignage delivery. Dry runs authenticate and GET only; no remote writes.

Contract: https://pisignage.com/homepage/pisignage-apidocs-v3.yaml
Credentials are supplied at runtime, never included in a configuration or report.
"""
from __future__ import annotations

import copy
import hashlib
import io
import json
import re
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from urllib.parse import quote, urlsplit


class DeliveryError(RuntimeError):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def transport(method, url, headers, body, timeout):
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.build_opener(NoRedirect).open(request, timeout=timeout) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as exc:
        # Do not include server response bodies or request headers in errors.
        return exc.code, dict(exc.headers), b''
    except Exception:
        raise DeliveryError(f"{method} transport failure; outcome may be ambiguous") from None


class PiSignageClient:
    def __init__(self, base_url, username, password_provider, *, dry_run=True,
                 send=transport, sleep=time.sleep, timeout=60):
        parsed = urlsplit(base_url)
        if (parsed.scheme != 'https' or not parsed.hostname
                or not parsed.hostname.endswith('.pisignage.com')
                or parsed.username or parsed.password or parsed.port
                or parsed.path.rstrip('/') != '/api' or parsed.query or parsed.fragment):
            raise ValueError('Use the account HTTPS /api URL without credentials or query parameters')
        self.base = base_url.rstrip('/')
        self.username, self.password_provider = username, password_provider
        self.dry_run, self.send, self.sleep, self.timeout = dry_run, send, sleep, timeout
        self._token = None

    def _call(self, method, path, payload=None, *, raw=None, content_type=None, login=False):
        if not path.startswith('/') or path.startswith('//') or '\\' in path or '#' in path:
            raise ValueError('Unexpected API path')
        if self.dry_run and method != 'GET' and not (login and path == '/session' and method == 'POST'):
            raise DeliveryError('Dry run prohibits piSignage mutations')
        body = raw if raw is not None else json.dumps(payload).encode() if payload is not None else None
        headers = {'Accept': 'application/json'}
        if body is not None:
            headers['Content-Type'] = content_type or 'application/json'
        if not login:
            if self._token is None:
                self.login()
            headers['x-access-token'] = self._token
        refreshed = False
        for attempt in range(4):
            status, response_headers, response_body = self.send(method, self.base + path, headers, body, self.timeout)
            if status == 401 and method == 'GET' and not refreshed:
                self.login()
                headers['x-access-token'] = self._token
                refreshed = True
                continue
            if method == 'GET' and (status == 429 or status >= 500) and attempt < 3:
                try:
                    delay = min(max(float(response_headers.get('Retry-After', 2 ** attempt)), 0), 30)
                except (ValueError, TypeError):
                    delay = 2 ** attempt
                self.sleep(delay)
                continue
            if not 200 <= status < 300:
                raise DeliveryError(f'{method} {path.split("?")[0]} failed: HTTP {status}')
            try:
                data = json.loads(response_body)
            except (ValueError, TypeError):
                raise DeliveryError('API returned a non-JSON response') from None
            if not isinstance(data, dict) or data.get('success') is False:
                raise DeliveryError('API reported an unsuccessful operation')
            if not login and data.get('success') is not True:
                raise DeliveryError('API success flag is missing')
            return data
        raise DeliveryError('GET authentication/retry limit reached')

    def login(self):
        password = self.password_provider()
        if not isinstance(password, str) or not password:
            raise DeliveryError('A runtime API password is required')
        response = self._call('POST', '/session',
                              {'email': self.username, 'password': password, 'getToken': True}, login=True)
        self._token = response.get('token') or (response.get('data') or {}).get('token')
        if not isinstance(self._token, str) or not self._token:
            raise DeliveryError('Authentication returned no token')

    def get(self, path):
        return self._call('GET', path).get('data')

    def post(self, path, payload):
        return self._call('POST', path, payload).get('data')

    def players(self):
        result, expected_count, expected_pages = [], None, None
        for page in range(100):
            data = self.get(f'/players?page={page}&per_page=100')
            if not isinstance(data, dict) or not isinstance(data.get('objects'), list):
                raise DeliveryError('Unexpected player list response')
            if expected_count is None:
                expected_count, expected_pages = int(data['count']), max(int(data['pages']), 1)
            if int(data['count']) != expected_count or int(data['page']) != page:
                raise DeliveryError('Player inventory changed during pagination')
            result.extend(data['objects'])
            if page + 1 >= expected_pages:
                if len(result) != expected_count or len({p['_id'] for p in result}) != len(result):
                    raise DeliveryError('Player inventory is incomplete or duplicated')
                return result
        raise DeliveryError('Player pagination limit exceeded')

    def upload(self, filename, payload, categories):
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*\.png', filename):
            raise ValueError('Unsafe upload filename')
        boundary = 'piimages' + uuid.uuid4().hex
        body = (f'--{boundary}\r\nContent-Disposition: form-data; name="assets"; filename="{filename}"'
                '\r\nContent-Type: image/png\r\n\r\n').encode() + payload + f'\r\n--{boundary}--\r\n'.encode()
        response = self._call('POST', '/files', raw=body, content_type='multipart/form-data; boundary=' + boundary)
        records = response.get('data')
        records = records if isinstance(records, list) else [records]
        if len(records) != 1 or not isinstance(records[0], dict):
            raise DeliveryError('Unexpected upload metadata; no playlist change was attempted')
        record = records[0]
        assigned = record.get('name')
        if not isinstance(assigned, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*\.png', assigned):
            raise DeliveryError('Upload did not return a safe assigned filename')
        if int(record.get('size', -1)) != len(payload):
            raise DeliveryError('Uploaded byte count does not match the source')
        self.post('/postupload', {'files': [record], 'categories': categories})
        return assigned


def _run_id(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', value):
        raise DeliveryError('Invalid batch ID')
    return value


def read_batch(store, batch_id='', *, environment='test', now=None, max_age_hours=36):
    """Store exposes read_json(relative) and read_bytes(relative), no writes here."""
    if not batch_id:
        pointer = store.read_json('latest.json')
        batch_id = _run_id(pointer.get('runId'))
        if pointer.get('manifestPath') != f'runs/{batch_id}/manifest.json' or pointer.get('successPath') != f'runs/{batch_id}/_SUCCESS.json':
            raise DeliveryError('Latest pointer paths do not match the batch ID')
    batch_id = _run_id(batch_id)
    prefix = f'runs/{batch_id}'
    manifest, marker = store.read_json(prefix + '/manifest.json'), store.read_json(prefix + '/_SUCCESS.json')
    if any(d.get('runId') != batch_id or d.get('status') != 'Succeeded' for d in (manifest, marker)):
        raise DeliveryError('Manifest and success marker do not identify a completed batch')
    if manifest.get('environment') != environment:
        raise DeliveryError('Source environment does not match delivery environment')
    stamp = datetime.fromisoformat(manifest['exportedAtUtc'].replace('Z', '+00:00'))
    now = now or datetime.now(timezone.utc)
    if stamp.tzinfo is None or not 0 <= (now - stamp).total_seconds() <= float(max_age_hours) * 3600:
        raise DeliveryError('Source batch is stale or future dated')
    images = manifest.get('images')
    if not isinstance(images, list) or not 1 <= len(images) <= 200:
        raise DeliveryError('Expected 1–200 configured images')
    seen, result = set(), []
    from PIL import Image
    for entry in sorted(images, key=lambda item: (int(item['order']), item['imageName'].lower())):
        name = entry['imageName']
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*\.png', name) or name.lower() in seen:
            raise DeliveryError('Invalid or duplicate source image name')
        seen.add(name.lower())
        expected = prefix + '/images/' + name
        if entry.get('relativePath') != expected:
            raise DeliveryError('Image path escapes or differs from the selected batch')
        payload = store.read_bytes(expected)
        if not 0 < len(payload) <= 50 * 1024 * 1024 or len(payload) != int(entry['bytes']) or hashlib.sha256(payload).hexdigest() != entry['sha256']:
            raise DeliveryError('Source image hash or size verification failed')
        with Image.open(io.BytesIO(payload)) as image:
            if image.format != 'PNG' or image.size != (int(entry['width']), int(entry['height'])):
                raise DeliveryError('Source image format or dimensions disagree with manifest')
            image.verify()
        result.append({**entry, 'payload': payload})
    return manifest, result


def group_ids(player):
    values = [player.get('group')] + list(player.get('otherGroups') or [])
    return {v.get('_id') if isinstance(v, dict) else v for v in values if v}


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def make_plan(client, config, manifest, images, journal=None):
    groups, players = client.get('/groups'), client.players()
    if not isinstance(groups, list):
        raise DeliveryError('Unexpected group list response')
    matches = [g for g in groups if g.get('name') == config['group_name']]
    if len(matches) != 1:
        raise DeliveryError('Target group missing or ambiguous; no target is guessed')
    group = matches[0]
    if config.get('group_id') and group['_id'] != config['group_id']:
        raise DeliveryError('Target group ID changed')
    playlist_name = config['playlist_name']
    playlist = client.get('/playlists/' + quote(playlist_name, safe=''))
    if not isinstance(playlist, dict) or playlist.get('name') != playlist_name or not isinstance(playlist.get('assets'), list):
        raise DeliveryError('Target playlist is missing or malformed')
    issues, warnings = [], []
    members = [p for p in players if group['_id'] in group_ids(p)]
    if len(members) != 1 or members[0].get('name') != config['player_name']:
        issues.append('Target group must contain only the expected player, including secondary memberships')
    target = next((p for p in members if p.get('name') == config['player_name']), None)
    if target and config.get('player_id') and target['_id'] != config['player_id']:
        issues.append('Target player ID changed')
    if not any(p.get('name') == playlist_name for p in group.get('playlists', [])):
        issues.append('Playlist is not already assigned to the intended group; dry run will not assign it')
    other_users = [p['name'] for p in players if p.get('name') != config['player_name'] and p.get('currentPlaylist') == playlist_name]
    if other_users:
        issues.append('Other players report this playlist: ' + ', '.join(other_users))
    references = [g for g in groups if g['_id'] != group['_id'] and any(p.get('name') == playlist_name for p in g.get('playlists', []))]
    if references:
        warnings.append('Other group references remain: ' + ', '.join(g['name'] for g in references))
        if set(g['_id'] for g in references) != set(config.get('acknowledged_shared_group_ids', [])):
            issues.append('Shared playlist references require an explicit reviewed acknowledgement before live use')
    if group.get('includeLabel'):
        issues.append('Label-based group expansion requires review before live delivery')
    if not target or target.get('isConnected') is not True:
        warnings.append('Target is offline; server acceptance would not prove player receipt')
    prefix = config.get('asset_prefix', 'fabric-tv-')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{1,39}-', prefix):
        raise DeliveryError('Use a safe integration-specific asset prefix ending with a dash')
    previous_map = (journal or {}).get('logicalToAssigned', {})
    initial = config.get('initial_asset_map', {})
    old_assets = {a['filename']: a for a in playlist['assets'] if isinstance(a, dict) and 'filename' in a}
    known = set(previous_map.values()) | set(initial.values())
    unrelated = [name for name in old_assets if name not in known]
    if unrelated:
        issues.append('Playlist contains unmapped assets; review the logical image mapping before replacement')
    uploads = []
    for image in images:
        old_name = previous_map.get(image['imageName']) or initial.get(image['imageName'])
        old_row = old_assets.get(old_name, {})
        duration = old_row.get('duration', image.get('duration', config.get('default_duration', 10)))
        if isinstance(duration, bool) or not isinstance(duration, (int, float)) or duration <= 0:
            raise DeliveryError('Invalid per-image duration')
        # Hash fixes the output length and gives deterministic names for this source batch.
        run_tag = hashlib.sha256(manifest['runId'].encode()).hexdigest()[:20]
        logical_tag = hashlib.sha256(image['imageName'].encode()).hexdigest()[:12]
        assigned = f'{prefix}{run_tag}-{logical_tag}-{image["sha256"][:12]}.png'
        uploads.append({'logicalName': image['imageName'], 'uploadName': assigned,
                        'duration': duration, 'bytes': image['bytes'], 'sha256': image['sha256'],
                        'previousFilename': old_name, 'rowTemplate': copy.deepcopy(old_row)})
    plan = {'mode': 'dry_run' if client.dry_run else 'live', 'runId': manifest['runId'],
            'environment': config['environment'], 'readyForLive': not issues, 'blockers': issues,
            'warnings': warnings, 'groupName': group['name'], 'groupId': group['_id'],
            'playlistName': playlist_name, 'playerName': config['player_name'],
            'playerOnline': bool(target and target.get('isConnected')), 'imageCount': len(uploads),
            'uploads': uploads, 'playlistFingerprint': fingerprint(playlist),
            'groupFingerprint': fingerprint(group), 'cleanup': 'disabled; previous assets retained',
            'piSignageMutationsPerformed': False}
    return plan, playlist, group


def deliver(client, config, manifest, images, state_store=None):
    """Live use requires a durable, exclusively locked state store. Never deletes assets."""
    key = hashlib.sha256((client.base + '|' + config['playlist_name']).encode()).hexdigest()[:24]
    previous = state_store.read_optional(f'delivery/{key}/latest.json') if state_store else None
    plan, playlist, group = make_plan(client, config, manifest, images, previous)
    if client.dry_run:
        return plan
    if not state_store:
        raise DeliveryError('Live mode requires a durable journal and exclusive lock')
    if plan['blockers']:
        raise DeliveryError('Live preflight blocked: ' + '; '.join(plan['blockers']))
    # A store-provided atomic exclusive lock is required, not an exists-then-put check.
    with state_store.lock(key):
        record_path = f'delivery/{key}/{manifest["runId"]}.json'
        record = state_store.read_optional(record_path)
        if record and record.get('status') == 'DeploymentAccepted':
            current = client.get('/playlists/' + quote(config['playlist_name'], safe=''))
            if fingerprint(current.get('assets')) != record.get('assetsFingerprint'):
                raise DeliveryError('Previously delivered playlist has changed; manual reconciliation required')
            return {**plan, 'status': 'PreviouslyAccepted', 'playerReceiptVerified': False}
        if record:
            raise DeliveryError('An incomplete or ambiguous attempt exists; reconcile it before retrying')
        record = {'status': 'Prepared', 'runId': manifest['runId'], 'sourceFingerprint': fingerprint(manifest),
                  'previousPlaylist': playlist, 'previousGroup': group, 'logicalToAssigned': {}}
        state_store.write(record_path, record)
        try:
            for image, upload in zip(images, plan['uploads']):
                record['status'] = 'UploadPending'
                record['pendingUpload'] = upload['uploadName']
                state_store.write(record_path, record)
                assigned = client.upload(upload['uploadName'], image['payload'], config.get('categories', []))
                if not assigned.startswith(config['asset_prefix']):
                    raise DeliveryError('Server returned an asset outside this integration prefix')
                record['logicalToAssigned'][image['imageName']] = assigned
                record['status'] = 'Uploaded'
                state_store.write(record_path, record)
            # Registration is queued by piSignage. Check metadata before touching the playlist.
            for upload in plan['uploads']:
                assigned = record['logicalToAssigned'][upload['logicalName']]
                for attempt in range(12):
                    metadata = client.get('/files/' + quote(assigned, safe=''))
                    if isinstance(metadata, dict) and metadata.get('name', metadata.get('filename')) == assigned:
                        break
                    client.sleep(5)
                else:
                    raise DeliveryError('Uploaded asset registration was not confirmed')
            current = client.get('/playlists/' + quote(config['playlist_name'], safe=''))
            if fingerprint(current) != plan['playlistFingerprint']:
                raise DeliveryError('Playlist changed during upload; existing playlist preserved')
            # Recheck isolation and scope immediately before the first playlist mutation.
            latest_plan, _, _ = make_plan(client, config, manifest, images, previous)
            if latest_plan['blockers'] or latest_plan['groupFingerprint'] != plan['groupFingerprint']:
                raise DeliveryError('Target group changed during upload')
            assets = []
            for upload in plan['uploads']:
                row = copy.deepcopy(upload['rowTemplate'])
                row.update(filename=record['logicalToAssigned'][upload['logicalName']],
                           duration=upload['duration'], selected=True)
                row.pop('deleted', None)
                row.pop('expired', None)
                assets.append(row)
            record['status'] = 'PlaylistUpdatePending'
            state_store.write(record_path, record)
            client.post('/playlists/' + quote(config['playlist_name'], safe=''), {'assets': assets})
            client.post('/playlistfiles', {'playlist': config['playlist_name'],
                                         'assets': [row['filename'] for row in assets]})
            saved = client.get('/playlists/' + quote(config['playlist_name'], safe=''))
            if saved.get('assets') != assets or {k:v for k,v in saved.items() if k != 'assets'} != {k:v for k,v in playlist.items() if k != 'assets'}:
                raise DeliveryError('Playlist read-back differs; no deployment was attempted')
            record['status'] = 'DeployPending'
            record['assetsFingerprint'] = fingerprint(assets)
            state_store.write(record_path, record)
            client.post('/groups/' + quote(group['_id'], safe=''), {'deploy': True})
            record['status'] = 'DeploymentAccepted'
            record['acceptedAtUtc'] = datetime.now(timezone.utc).isoformat()
            state_store.write(record_path, record)
            state_store.write(f'delivery/{key}/latest.json', record)
            return {**plan, 'status': 'DeploymentAccepted', 'piSignageMutationsPerformed': True,
                    'playerReceiptVerified': False, 'cleanup': 'disabled; previous assets retained'}
        except Exception:
            # Preserve the last checkpoint, including pending calls. Never blindly repeat a POST.
            raise DeliveryError('Delivery stopped; inspect the private journal and reconcile the last checkpoint') from None
