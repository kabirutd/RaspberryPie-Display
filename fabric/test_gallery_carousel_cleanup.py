import copy
import unittest
from gallery_carousel_cleanup import empty_ledger,plan_cleanup,verify_backups,commit_cleanup,digest
from gallery_cleanup_pipeline import with_carousel_cleanup
from gallery_release import daily_profile, validate_daily_profile, walk_activities, STORAGE


def fixture():
    image=lambda name:dict(name=name,sha256='a'*64,bytes=10)
    policy=dict(backupRetentionDays=30,maxDeletesPerRun=20,targets={'Gallery':dict(
        consumerId='main',sharedUseReviewed=True,protectedFiles=['protected.png'],sharedConsumers={'other':['shared.png']})})
    ledger=empty_ledger('Gallery','main')
    ledger['assets']={name:dict(image(name),state='active',owner='main') for name in
        ['current.png','retired.png','shared.png','protected.png','changed.png','absent.png']}
    publication=dict(batchId='batch',htmlSha256='b'*64,carouselImageCount=1,carouselImages=[image('current.png')])
    inventory=[dict(name=n,type='File') for n in ['current.png','retired.png','shared.png','protected.png','changed.png','unknown.png']]
    return publication,inventory,ledger,policy


class CarouselCleanupTests(unittest.TestCase):
    def pipeline_fixture(self):
        lake=dict(type='Binary',typeProperties=dict(location=dict(type='LakehouseLocation',fileName='x.png',folderPath='stage')),
            connectionSettings=dict(properties=dict(type='Lakehouse',typeProperties=dict(workspaceId='dev',artifactId='dev',rootFolder='Files'))))
        sp=dict(type='Binary',typeProperties=dict(location=dict(type='SharePointOnlineFileLocation',fileName='x.png',folderPath='Gallery')),
                externalReferences=dict(connection='approved-existing-native-connection'))
        upload=dict(name='Upload_Carousel_Image',type='Copy',typeProperties=dict(source=dict(datasetSettings=lake),sink=dict(datasetSettings=sp)))
        generate=dict(name='Prepare_Or_Stage_Gallery',type='TridentNotebook',typeProperties=dict(parameters={}))
        loop=dict(name='Upload_Carousel_Images',type='ForEach',typeProperties=dict(activities=[upload]))
        return dict(properties=dict(parameters=dict(CAROUSEL_FOLDER_PATH=dict(type='String',defaultValue='Gallery'),SHAREPOINT_HTML_FILENAME=dict(type='String',defaultValue='power-bi-dev.html')),
            activities=[generate,loop,dict(copy.deepcopy(upload),name='Upload_Lossless_HTML_Archive'),dict(copy.deepcopy(upload),name='Upload_Lossless_HTML_Latest')]))

    def test_pipeline_cleanup_is_after_publication_and_disabled_by_default(self):
        result=with_carousel_cleanup(self.pipeline_fixture(),workspace_id='dev',notebook_id='helper')
        self.assertFalse(result['properties']['parameters']['CAROUSEL_DELETE_ENABLED']['defaultValue'])
        sequence=result['properties']['activities'][4:]
        self.assertEqual(sequence[0]['dependsOn'][0]['activity'],'Upload_Lossless_HTML_Latest')
        self.assertFalse(any(a['type']=='IfCondition' for a in sequence))
        actions=list(walk_activities(sequence));remove=next(a for a in actions if a['type']=='Delete')
        self.assertFalse(remove['typeProperties']['storeSettings']['recursive'])
        self.assertEqual(remove['typeProperties']['datasetSettings']['typeProperties']['location']['fileName']['value'],'@item().name')
        self.assertEqual(remove['policy']['retry'],0)

    def test_cleanup_promotion_maps_helpers_and_backup_sink_and_rejects_dev_reference(self):
        source=with_carousel_cleanup(self.pipeline_fixture(),workspace_id='dev',notebook_id='dev-helper')
        with self.assertRaises(ValueError):daily_profile(source,environment='prod',notebook_id='main')
        mapped=daily_profile(source,environment='prod',notebook_id='main',cleanup_notebook_id='prod-helper',carousel_folder_path='Approved prod library')
        self.assertTrue(validate_daily_profile(mapped,environment='prod',notebook_id='main',cleanup_notebook_id='prod-helper'))
        backup=next(a for a in walk_activities(mapped['properties']['activities']) if a['name']=='Backup_Retired_Carousel_Image')
        backup['typeProperties']['sink']['datasetSettings']['connectionSettings']['properties']['typeProperties']['workspaceId']=STORAGE['dev']['workspaceId']
        with self.assertRaises(ValueError):validate_daily_profile(mapped,environment='prod',notebook_id='main',cleanup_notebook_id='prod-helper')

    def test_exact_ownership_shared_current_unknown_and_missing_protection(self):
        pub,inv,ledger,policy=fixture();saved=copy.deepcopy(ledger)
        plan=plan_cleanup(pub,inv,ledger,policy,folder_path='Gallery')
        self.assertEqual({x['name'] for x in plan['candidates']},{'retired.png','changed.png'})
        self.assertEqual({x['name'] for x in plan['held']},{'shared.png','protected.png'})
        self.assertEqual(plan['alreadyAbsent'],['absent.png']);self.assertEqual(ledger,saved)

    def test_changed_content_is_held_and_preview_cannot_remove(self):
        pub,inv,ledger,policy=fixture();plan=plan_cleanup(pub,inv,ledger,policy,folder_path='Gallery')
        observed={'retired.png':dict(sha256='a'*64,bytes=10),'changed.png':dict(sha256='c'*64,bytes=10)}
        checked=verify_backups(plan,observed,ledger,policy,delete_enabled=False)
        self.assertEqual(checked['deleteCandidates'],[]);self.assertEqual(len(checked['changed']),1)
        unchanged,result=commit_cleanup(plan,checked,ledger,policy,inv,run_id='run',now='now')
        self.assertEqual(unchanged,ledger);self.assertEqual(result['status'],'PreviewVerified')

    def test_only_hash_verified_retirement_commits_and_preserves_shared_assets(self):
        pub,inv,ledger,policy=fixture();ledger['assets']['current.png']['shared']=True
        plan=plan_cleanup(pub,inv,ledger,policy,folder_path='Gallery')
        checked=verify_backups(plan,{'retired.png':dict(sha256='a'*64,bytes=10)},ledger,policy,delete_enabled=True)
        with self.assertRaises(ValueError):commit_cleanup(plan,checked,ledger,policy,inv,run_id='run',now='now')
        inv=[x for x in inv if x['name']!='retired.png']
        updated,result=commit_cleanup(plan,checked,ledger,policy,inv,run_id='run',now='now')
        self.assertEqual(updated['assets']['retired.png']['state'],'retired')
        self.assertEqual(updated['assets']['changed.png']['state'],'held-modified')
        self.assertEqual(updated['assets']['shared.png']['state'],'active')
        self.assertTrue(updated['assets']['current.png']['shared'])
        self.assertEqual(result['removed'],1)

    def test_policy_or_ledger_changes_block_removal(self):
        pub,inv,ledger,policy=fixture();plan=plan_cleanup(pub,inv,ledger,policy,folder_path='Gallery')
        policy['targets']['Gallery']['protectedFiles'].append('retired.png')
        with self.assertRaises(ValueError):verify_backups(plan,{},ledger,policy,delete_enabled=True)
        policy['targets']['Gallery']['protectedFiles'].pop();ledger['generation']+=1
        with self.assertRaises(ValueError):verify_backups(plan,{},ledger,policy,delete_enabled=True)

    def test_missing_current_files_wrong_scope_and_limit_block_cleanup(self):
        pub,inv,ledger,policy=fixture()
        for mutation in ('missing','scope','limit','retention','review'):
            p,i,l,c=copy.deepcopy((pub,inv,ledger,policy))
            if mutation=='missing':i=[x for x in i if x['name']!='current.png']
            if mutation=='scope':l['folderPath']='Another'
            if mutation=='limit':c['maxDeletesPerRun']=1
            if mutation=='retention':c['backupRetentionDays']=29
            if mutation=='review':c['targets']['Gallery']['sharedUseReviewed']=False
            with self.assertRaises(ValueError):plan_cleanup(p,i,l,c,folder_path='Gallery')

    def test_path_escape_and_duplicate_names_are_rejected(self):
        pub,inv,ledger,policy=fixture()
        for name in ['../old.png','sub/old.png','*.png','old.html']:
            p=copy.deepcopy(pub);p['carouselImages'][0]['name']=name
            with self.assertRaises(ValueError):plan_cleanup(p,inv,ledger,policy,folder_path='Gallery')
        pub['carouselImages']*=2
        with self.assertRaises(ValueError):plan_cleanup(pub,inv,ledger,policy,folder_path='Gallery')


if __name__=='__main__':unittest.main()
