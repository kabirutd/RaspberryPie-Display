"""Daily sender mapping and private recipient JSON contracts. No real mail."""
import base64
import copy
import hashlib
import unittest
from gallery_cleanup_pipeline import with_carousel_cleanup
from gallery_delivery_pipeline import with_delivery
from gallery_delivery_email import prepare_delivery
from gallery_release import daily_email_profile, validate_daily_email_profile
import test_gallery_carousel_cleanup as cleanup_tests
from test_gallery_mail_sender import synthetic_gallery


def fixture():
    base = cleanup_tests.CarouselCleanupTests.pipeline_fixture(None)
    return with_carousel_cleanup(base, workspace_id='dev', notebook_id='dev-cleanup')


def key_activity():
    return dict(name='GetSendGridKey', type='WebActivity', policy=dict(retry=3),
        typeProperties=dict(method='GET', url='https://approved-mail-credential.example/secret',
                            externalReferences=dict(connection='explicit-approved-prod-connection')))


class DailyGalleryEmailTests(unittest.TestCase):
    def test_sender_follows_cleanup_and_keeps_secret_and_payload_masked(self):
        source = fixture(); saved = copy.deepcopy(source)
        result = with_delivery(source, workspace_id='dev', sender_notebook_id='sender',
                               secret_activity=key_activity(), send_parameter='SEND_GALLERY_EMAIL')
        self.assertEqual(source, saved)
        email = result['properties']['activities'][-1]
        self.assertEqual(email['dependsOn'], [dict(activity='Commit_Carousel_Cleanup', dependencyConditions=['Succeeded'])])
        self.assertFalse(result['properties']['parameters']['SEND_GALLERY_EMAIL']['defaultValue'])
        for action in email['typeProperties']['ifTrueActivities']:
            self.assertTrue(action['policy']['secureInput'])
            self.assertTrue(action['policy']['secureOutput'])
            self.assertEqual(action['policy']['retry'], 0)
        sender = email['typeProperties']['ifTrueActivities'][1]
        self.assertEqual(sender['typeProperties']['parameters']['BATCH_ID']['type'], 'string')
        self.assertNotIn('AttachmentBase64', sender['typeProperties']['parameters'])
        self.assertEqual(email['typeProperties']['ifFalseActivities'][0]['typeProperties']['parameters']['SENDGRID_API_KEY']['value'], '')

    def test_explicit_production_sender_mapping_and_tamper_rejection(self):
        args = dict(environment='prod', notebook_id='prod-gallery', cleanup_notebook_id='prod-cleanup',
                    carousel_folder_path='Approved library', sender_notebook_id='prod-sender', secret_activity=key_activity())
        result = daily_email_profile(fixture(), **args, email_enabled=True)
        self.assertTrue(validate_daily_email_profile(result, **{k:v for k,v in args.items() if k!='carousel_folder_path'}))
        self.assertTrue(result['properties']['parameters']['SEND_GALLERY_EMAIL']['defaultValue'])
        for change in ('sender', 'connection', 'mask', 'dependency'):
            bad = copy.deepcopy(result);email = bad['properties']['activities'][-1]
            if change=='sender':email['typeProperties']['ifTrueActivities'][1]['typeProperties']['notebookId']='dev-sender'
            if change=='connection':email['typeProperties']['ifTrueActivities'][0]['typeProperties']['externalReferences']['connection']='dev-connection'
            if change=='mask':email['typeProperties']['ifTrueActivities'][1]['policy']['secureInput']=False
            if change=='dependency':email['dependsOn'][0]['activity']='Prepare_Or_Stage_Gallery'
            with self.assertRaises(ValueError):
                validate_daily_email_profile(bad, **{k:v for k,v in args.items() if k!='carousel_folder_path'})

    def test_recipient_json_both_mode_and_attachment_hash(self):
        payload,_ = synthetic_gallery()
        meta = dict(batchId='20261214T140000Z-test', htmlSha256=hashlib.sha256(payload).hexdigest(), imageCount=6)
        config = dict(enabled=True, mode='both', recipients=['owner@vinsonprocess.com'],
                      approvedRecipients=['owner@vinsonprocess.com'],
                      sitePagesUrl='https://vinsonprocess.sharepoint.com/sites/DigitalSolutions-MicrsoftFabric2/SitePages')
        compact,body,evidence = prepare_delivery(payload,meta,config)
        self.assertEqual(base64.b64decode(body['attachments'][0]['content']), compact)
        self.assertEqual(evidence['attachmentSha256'], hashlib.sha256(compact).hexdigest())
        self.assertIn(meta['batchId'], evidence['archiveUrl'])
        self.assertEqual(evidence['recipientCount'], 1)
        self.assertEqual(evidence['deliveryKey'], prepare_delivery(payload,meta,config)[2]['deliveryKey'])
        for patch in (dict(recipients=['other@vinsonprocess.com']),
                      dict(recipients=['owner@vinsonprocess.com']*2),
                      dict(mode='invalid'), dict(enabled='true'), dict(maxMessageBytes=1)):
            with self.assertRaises(ValueError):prepare_delivery(payload,meta,dict(config,**patch))


if __name__=='__main__':unittest.main()
