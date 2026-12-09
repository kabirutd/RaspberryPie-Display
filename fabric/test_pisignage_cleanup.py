import copy
import hashlib
import unittest
from pisignage_cleanup import cleanup_after_delivery,register_batch,prefix
from pisignage_delivery import DeliveryError


def record(run, day):
    name='fabric-tv-'+run+'.png';payload=run.encode()
    return {'runId':run,'status':'DeploymentAccepted','acceptedAtUtc':f'2026-12-{day:02d}T12:00:00Z',
            'sourceHash':run,'playlistName':'TV','apiBase':'https://pisignage.com/api',
            'previousPlaylist':{'name':'TV'},'previousGroup':{'_id':'g'},
            'newAssets':[{'filename':name,'duration':20}],
            'recoveryImages':[{'filename':name,'path':'recovery/'+run,'sha256':hashlib.sha256(payload).hexdigest(),'bytes':len(payload)}]}


class Store:
    def __init__(self):
        self.data={prefix('key')+'/deployments/'+r+'.json':record(r,d) for r,d in [('old',1),('previous',2),('current',3)]}
        self.binary={'recovery/'+x:x.encode() for x in ['old','previous','current']}
    def optional(self,path):return copy.deepcopy(self.data.get(path))
    def write(self,path,value):self.data[path]=copy.deepcopy(value)
    def records(self,directory):return [copy.deepcopy(v) for k,v in self.data.items() if k.startswith(directory+'/')]
    def read_bytes(self,path):return self.binary[path]
    def put_bytes(self,path,value):self.binary[path]=value


class Api:
    def __init__(self):
        self.rows=[{'name':'TV','assets':record('current',3)['newAssets']},{'name':'TV_OFF','assets':[]}]
        self.groups=[{'_id':'g','name':'Pilot','playlists':[{'name':'TV'}],
                      'assets':['fabric-tv-old.png','fabric-tv-previous.png','fabric-tv-current.png'],
                      'deployedAssets':['fabric-tv-old.png','fabric-tv-previous.png','fabric-tv-current.png']}]
        self.files={'fabric-tv-'+x+'.png' for x in ['old','previous','current']}
        self.files.add('manual.png');self.mutations=[];self.delete_timeout=False;self.never_clear=False
    def get(self,path):
        if path=='/files':return {'files':sorted(self.files)}
        if path=='/playlists':return copy.deepcopy(self.rows)
        if path=='/groups':return copy.deepcopy(self.groups)
        if path.startswith('/playlists/'):return copy.deepcopy(next(x for x in self.rows if x['name']==path.split('/')[-1]))
        if path=='/groups/g':return copy.deepcopy(self.groups[0])
        raise AssertionError(path)
    def post(self,path,body):
        assert path=='/groups/g'
        self.mutations.append(('POST',path));old=self.groups[0]['deployedAssets']
        self.groups[0]=copy.deepcopy(body)
        self.groups[0]['deployedAssets']=old if self.never_clear else list(body['assets'])
    def call(self,method,path):
        assert method=='DELETE'
        filename=path.split('/')[-1]
        assert filename not in self.groups[0]['assets'] and filename not in self.groups[0]['deployedAssets']
        self.mutations.append((method,filename));self.files.remove(filename)
        if self.delete_timeout:raise DeliveryError('outcome uncertain')
        return {'success':True}


def parameters():
    return {'CLEANUP_ENABLED':True,'DRY_RUN':False,'CLEANUP_KEEP_BATCHES':2,'CLEANUP_MAX_DELETE_FILES':50,
            'PLAYLIST_NAME':'TV','GROUP_ID':'g','GROUP_NAME':'Pilot','BASE_URL':'https://pisignage.com/api','DEPLOY_GROUP':True}


class Tests(unittest.TestCase):
    def test_prunes_both_group_records_then_deletes_only_old_owned_asset(self):
        api=Api();store=Store();schedule=copy.deepcopy(api.groups[0]['playlists'])
        result=cleanup_after_delivery(api,store,'key','current',parameters())
        self.assertEqual(result['status'],'Completed');self.assertEqual(result['deletedCount'],1)
        self.assertEqual(api.mutations,[('POST','/groups/g'),('DELETE','fabric-tv-old.png')])
        self.assertEqual(api.groups[0]['playlists'],schedule);self.assertIn('manual.png',api.files)
        self.assertIn('fabric-tv-previous.png',api.files);self.assertIn('fabric-tv-current.png',api.files)
    def test_repeat_does_not_repeat_mutations(self):
        api=Api();store=Store();cleanup_after_delivery(api,store,'key','current',parameters());before=len(api.mutations)
        self.assertEqual(cleanup_after_delivery(api,store,'key','current',parameters())['status'],'AlreadyCompleted')
        self.assertEqual(len(api.mutations),before)
    def test_shared_nested_playlist_reference_is_protected(self):
        api=Api();api.rows.append({'name':'Other','assets':[],'zones':{'image':'/media/fabric-tv-old.png'}})
        result=cleanup_after_delivery(api,Store(),'key','current',parameters())
        self.assertEqual(result['status'],'NoCandidates');self.assertEqual(api.mutations,[])
    def test_other_group_deployed_reference_is_protected(self):
        api=Api();api.groups.append({'_id':'other','deployedAssets':['fabric-tv-old.png']})
        self.assertEqual(cleanup_after_delivery(api,Store(),'key','current',parameters())['status'],'NoCandidates')
        self.assertEqual(api.mutations,[])
    def test_staging_never_prunes_the_production_group(self):
        api=Api();p=parameters();p['DEPLOY_GROUP']=False
        self.assertEqual(cleanup_after_delivery(api,Store(),'key','current',p)['status'],'NoCandidates')
        self.assertEqual(api.mutations,[])
    def test_staging_cleans_only_group_unreferenced_files(self):
        api=Api();p=parameters();p['DEPLOY_GROUP']=False
        api.groups[0]['assets'].remove('fabric-tv-old.png');api.groups[0]['deployedAssets'].remove('fabric-tv-old.png')
        result=cleanup_after_delivery(api,Store(),'key','current',p)
        self.assertEqual(result['status'],'Completed');self.assertEqual(api.mutations,[('DELETE','fabric-tv-old.png')])
    def test_bad_recovery_copy_stops_before_group_mutations(self):
        api=Api();store=Store();store.binary['recovery/old']=b'bad'
        self.assertEqual(cleanup_after_delivery(api,store,'key','current',parameters())['status'],'Failed')
        self.assertEqual(api.mutations,[])
    def test_missing_previous_good_batch_protects_older_assets(self):
        api=Api();api.files.remove('fabric-tv-previous.png')
        self.assertEqual(cleanup_after_delivery(api,Store(),'key','current',parameters())['status'],'Failed')
        self.assertEqual(api.mutations,[])
    def test_previously_deleted_assets_are_not_candidates(self):
        api=Api();api.files.remove('fabric-tv-old.png')
        self.assertEqual(cleanup_after_delivery(api,Store(),'key','current',parameters())['status'],'NoCandidates')
        self.assertEqual(api.mutations,[])
    def test_recovery_checkpoint_protects_old_assets(self):
        api=Api();store=Store();store.write(prefix('key')+'/recovery.json',{'assetNames':['fabric-tv-old.png']})
        self.assertEqual(cleanup_after_delivery(api,store,'key','current',parameters())['status'],'NoCandidates')
    def test_uncertain_delete_is_not_automatically_retried(self):
        api=Api();api.delete_timeout=True;store=Store()
        result=cleanup_after_delivery(api,store,'key','current',parameters())
        self.assertEqual(result['status'],'Failed');self.assertTrue(result['requiresReconciliation'])
        count=len(api.mutations)
        self.assertEqual(cleanup_after_delivery(api,store,'key','current',parameters())['status'],'Failed')
        self.assertEqual(cleanup_after_delivery(api,store,'key','current',parameters())['status'],'Failed')
        self.assertEqual(len(api.mutations),count)
    def test_deployed_record_must_clear_before_deleting(self):
        from unittest.mock import patch
        api=Api();api.never_clear=True
        with patch('pisignage_cleanup.time.sleep'):
            result=cleanup_after_delivery(api,Store(),'key','current',parameters())
        self.assertEqual(result['status'],'Failed');self.assertFalse(any(x[0]=='DELETE' for x in api.mutations))
    def test_dynamic_label_scope_fails_closed(self):
        api=Api();api.groups.append({'_id':'other','includeLabel':['all']})
        self.assertEqual(cleanup_after_delivery(api,Store(),'key','current',parameters())['status'],'Failed')
        self.assertEqual(api.mutations,[])
    def test_only_accepted_delivery_can_register(self):
        store=Store();r=record('bad',4);r['status']='UploadPending'
        with self.assertRaises(DeliveryError):register_batch(store,'key',r,[],parameters())
    def test_registration_keeps_original_acceptance_time_on_repeat(self):
        store=Store();r=record('new',4);payload=b'new'
        images=[{'payload':payload,'sha256':hashlib.sha256(payload).hexdigest()}]
        first=register_batch(store,'key',r,images,parameters());r['acceptedAtUtc']='2026-12-09T12:00:00Z'
        self.assertEqual(register_batch(store,'key',r,images,parameters())['acceptedAtUtc'],first['acceptedAtUtc'])
    def test_skips_reference_added_after_group_prune(self):
        class Changed(Api):
            def post(self,path,body):
                super().post(path,body);self.rows.append({'name':'new-consumer','assets':[{'filename':'fabric-tv-old.png'}]})
        api=Changed();result=cleanup_after_delivery(api,Store(),'key','current',parameters())
        self.assertEqual(result['status'],'Failed');self.assertIn('fabric-tv-old.png',api.files)
        self.assertFalse(any(x[0]=='DELETE' for x in api.mutations))


if __name__=='__main__':unittest.main()
