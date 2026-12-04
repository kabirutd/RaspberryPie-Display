import copy
import hashlib
import io
import json
import unittest
from datetime import datetime, timezone

from PIL import Image
from pisignage_delivery import DeliveryError, PiSignageClient, deliver, make_plan, read_batch
from build_delivery_bundle import extend_pipeline, notebook

NOW = datetime(2026, 12, 3, 15, tzinfo=timezone.utc)


def fixture():
    image = io.BytesIO()
    Image.new('RGB', (20, 10), 'navy').save(image, format='PNG')
    payload = image.getvalue()
    entries = [{'imageName': name, 'order': order, 'duration': 10,
                'relativePath': 'runs/batch/images/' + name, 'bytes': len(payload),
                'sha256': hashlib.sha256(payload).hexdigest(), 'width': 20, 'height': 10,
                'payload': payload} for order, name in enumerate(['one.png', 'two.png'])]
    manifest = {'schemaVersion': 1, 'status': 'Succeeded', 'runId': 'batch',
                'environment': 'test', 'exportedAtUtc': NOW.isoformat(),
                'images': [{k:v for k,v in item.items() if k != 'payload'} for item in entries]}
    config = {'environment': 'test', 'group_name': 'Pilot', 'group_id': 'g1',
              'playlist_name': 'Operations', 'player_name': 'Pi02', 'player_id': 'p1',
              'asset_prefix': 'fabric-tv-', 'initial_asset_map': {'one.png':'old1.png', 'two.png':'old2.png'}}
    return config, manifest, entries


class Reader:
    def __init__(self, manifest, images):
        self.manifest, self.images = manifest, images
    def read_json(self, path):
        if path == 'latest.json':
            return {'runId': 'batch', 'manifestPath': 'runs/batch/manifest.json',
                    'successPath': 'runs/batch/_SUCCESS.json'}
        if path.endswith('_SUCCESS.json'):
            return {'runId': 'batch', 'status': 'Succeeded'}
        return self.manifest
    def read_bytes(self, path):
        return next(i['payload'] for i in self.images if i['relativePath'] == path)


class Account:
    dry_run = True
    base = 'https://example.pisignage.com/api'
    def __init__(self):
        self.groups = [{'_id':'g1', 'name':'Pilot', 'playlists':[{'name':'Operations'}]}]
        self._players = [{'_id':'p1', 'name':'Pi02', 'group':{'_id':'g1'},
                          'currentPlaylist':'Operations', 'isConnected':True}]
        self.playlist = {'name':'Operations', 'layout':'1', 'settings':{'ticker':{'enable':True}},
                         'assets':[{'filename':'old1.png','duration':15,'fullscreen':True},
                                   {'filename':'old2.png','duration':7,'fullscreen':False}]}
    def get(self, path):
        return copy.deepcopy(self.groups if path == '/groups' else self.playlist)
    def players(self):
        return copy.deepcopy(self._players)
    def post(self, *args):
        raise AssertionError('A dry run attempted a POST')


class DeliveryTests(unittest.TestCase):
    def test_dry_run_checks_all_images_and_keeps_individual_durations(self):
        config, manifest, images = fixture()
        original = copy.deepcopy(manifest)
        result = deliver(Account(), config, manifest, images)
        self.assertTrue(result['readyForLive'])
        self.assertFalse(result['piSignageMutationsPerformed'])
        self.assertEqual([u['duration'] for u in result['uploads']], [15,7])
        self.assertEqual(manifest, original)
        self.assertEqual(result, deliver(Account(), config, manifest, images))

    def test_multiple_group_members_blocks_even_secondary_member(self):
        config, manifest, images = fixture(); account = Account()
        account._players.append({'_id':'p2','name':'Other','group':{'_id':'g2'},'otherGroups':[{'_id':'g1'}]})
        result = deliver(account, config, manifest, images)
        self.assertFalse(result['readyForLive'])
        self.assertIn('secondary memberships', result['blockers'][0])

    def test_shared_reference_is_distinct_from_reported_playback(self):
        config, manifest, images = fixture(); account = Account()
        account.groups.append({'_id':'g2','name':'Shared','playlists':[{'name':'Operations'}]})
        plan = deliver(account, config, manifest, images)
        self.assertIn('Shared', plan['warnings'][0])
        self.assertFalse(plan['readyForLive'])
        config['acknowledged_shared_group_ids']=['g2']
        self.assertTrue(deliver(account, config, manifest, images)['readyForLive'])
        account._players.append({'_id':'p2','name':'Other','currentPlaylist':'Operations'})
        self.assertFalse(deliver(account, config, manifest, images)['readyForLive'])

    def test_unmapped_playlist_content_is_not_silently_removed(self):
        config, manifest, images = fixture(); account = Account()
        account.playlist['assets'].append({'filename':'announcement.png','duration':10})
        self.assertFalse(deliver(account, config, manifest, images)['readyForLive'])

    def test_missing_or_renamed_group_never_falls_back_to_default(self):
        config, manifest, images = fixture(); config['group_name']='Missing'
        with self.assertRaises(DeliveryError): deliver(Account(), config, manifest, images)

    def test_source_hash_marker_freshness_and_paths(self):
        _, manifest, images = fixture(); reader=Reader(manifest,images)
        verified, loaded = read_batch(reader, now=NOW)
        self.assertEqual(len(loaded),2)
        images[0]['payload'] += b'corrupt'
        with self.assertRaises(DeliveryError): read_batch(reader, now=NOW)
        _, manifest, images = fixture(); reader=Reader(manifest,images)
        manifest['images'][0]['relativePath']='runs/another/images/one.png'
        with self.assertRaises(DeliveryError): read_batch(reader, now=NOW)
        _, manifest, images = fixture(); manifest['exportedAtUtc']='2026-11-01T00:00:00+00:00'
        with self.assertRaises(DeliveryError): read_batch(Reader(manifest,images), now=NOW)

    def test_dry_client_allows_login_get_but_blocks_all_mutation_methods(self):
        calls=[]
        def send(method,url,headers,body,timeout):
            calls.append((method,url))
            data={'token':'fake'} if url.endswith('/session') else {'success':True,'data':[]}
            return 200,{},json.dumps(data).encode()
        client=PiSignageClient(Account.base,'api-user',lambda:'not-a-real-password',send=send)
        self.assertEqual(client.get('/groups'),[])
        for method,path in [('POST','/files'),('POST','/groups/g1'),('DELETE','/files/old.png')]:
            with self.assertRaises(DeliveryError): client._call(method,path,{})
        self.assertEqual([c[0] for c in calls],['POST','GET'])

    def test_false_success_and_redirects_fail_without_echoing_body(self):
        for status,body in [(200,b'{"success": false, "stat_message": "secret"}'),(302,b'secret')]:
            client=PiSignageClient(Account.base,'user',lambda:'password',send=lambda *a:(status,{},body))
            client._token='fake'
            with self.assertRaises(DeliveryError) as result: client.get('/groups')
            self.assertNotIn('secret',str(result.exception))

    def test_ambiguous_mutation_is_not_retried(self):
        calls=[]
        def send(*args): calls.append(args); raise DeliveryError('transport failure')
        client=PiSignageClient(Account.base,'user',lambda:'password',dry_run=False,send=send)
        client._token='fake'
        with self.assertRaises(DeliveryError): client.post('/groups/g1',{'deploy':True})
        self.assertEqual(len(calls),1)

    def test_live_is_blocked_without_durable_lock_store(self):
        config,manifest,images=fixture(); account=Account(); account.dry_run=False
        with self.assertRaisesRegex(DeliveryError,'durable journal'): deliver(account,config,manifest,images)

    def test_pipeline_extension_preserves_export_and_uses_success_dependency(self):
        content={'properties':{'parameters':{'mode':{'type':'String','defaultValue':'export'}},
                               'activities':[{'name':'Export_Report_Images_To_OneLake','type':'TridentNotebook'}]}}
        original=copy.deepcopy(content)
        result=extend_pipeline(content,'notebook','workspace')
        self.assertEqual(content,original)
        self.assertEqual(result['properties']['activities'][0],original['properties']['activities'][0])
        self.assertEqual(result['properties']['activities'][1]['dependsOn'][0]['dependencyConditions'],['Succeeded'])
        self.assertTrue(result['properties']['activities'][1]['policy']['secureOutput'])

    def test_generated_notebook_compiles_and_has_no_password_parameter(self):
        nb=notebook()
        for cell in nb['cells']:
            if cell['cell_type']=='code': compile(''.join(cell['source']),'<generated-cell>','exec')
        params=''.join(nb['cells'][1]['source'])
        self.assertNotIn('password',params.lower())
        self.assertIn("delivery_mode = 'dry_run'",params)


if __name__=='__main__': unittest.main()
