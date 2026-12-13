import base64
import copy
import hashlib
import unittest

from gallery_sendgrid import attachment_plan, helper_definition, transport_part, reassemble_parts, mail_pipeline_definition


class GallerySendGridTests(unittest.TestCase):
    def setUp(self):
        self.recipient = 'owner@example.com'
        self.payload = b'<html><body>snapshot</body></html>'
        self.meta = dict(filename='gallery.html', batchId='batch-1',
                         htmlSha256=hashlib.sha256(self.payload).hexdigest())
        self.config = dict(recipients=[self.recipient], approvedRecipients=[self.recipient],
                           galleryUrl='https://vinsonprocess.sharepoint.com/sites/pilot/SitePages/gallery.html',
                           galleryBatchId='batch-1', publicationAccepted=True)

    def test_attachment_is_exact_validated_gallery(self):
        plan = attachment_plan(self.payload, self.meta, self.config, approved_recipient=self.recipient)
        self.assertEqual(base64.b64decode(plan['AttachmentBase64']), self.payload)
        self.assertIn('SharePoint', plan['HtmlBody'])

    def test_recipient_expansion_is_rejected(self):
        cfg = dict(self.config, recipients=[self.recipient, 'other@example.com'])
        with self.assertRaises(ValueError):
            attachment_plan(self.payload, self.meta, cfg, approved_recipient=self.recipient)

    def test_corrupted_attachment_or_wrong_link_batch_is_rejected(self):
        with self.assertRaises(ValueError):
            attachment_plan(b'changed', self.meta, self.config, approved_recipient=self.recipient)
        with self.assertRaises(ValueError):
            attachment_plan(self.payload, self.meta, dict(self.config, galleryBatchId='batch-2'),
                            approved_recipient=self.recipient)

    def test_helper_is_disabled_secure_and_does_not_modify_original(self):
        original = dict(properties=dict(activities=[
            dict(name='GetSendGridKey', policy={}, typeProperties={}),
            dict(name='SendEmail', policy={}, typeProperties={})]))
        saved = copy.deepcopy(original)
        helper = helper_definition(original, approved_recipient=self.recipient)
        self.assertEqual(original, saved)
        self.assertFalse(helper['properties']['parameters']['SEND_ENABLED']['defaultValue'])
        branch = helper['properties']['activities'][0]['typeProperties']
        self.assertEqual(branch['ifFalseActivities'], [])
        for action in branch['ifTrueActivities']:
            self.assertTrue(action['policy']['secureInput'])
            self.assertTrue(action['policy']['secureOutput'])
            self.assertEqual(action['policy']['retry'], 0)
        body = branch['ifTrueActivities'][1]['typeProperties']['body']['value']
        self.assertIn(self.recipient, body)
        self.assertIn('setProperty', body)
        self.assertNotIn('@{', body)

    def test_transport_reassembles_exact_bytes_and_rejects_duplicates(self):
        plan = attachment_plan(self.payload, self.meta, self.config, approved_recipient=self.recipient)
        parts = [transport_part(plan, n, chunk_chars=24) for n in [0, 1]]
        self.assertEqual(reassemble_parts(parts, self.meta['htmlSha256']), self.payload)
        with self.assertRaises(ValueError):
            reassemble_parts([parts[0], parts[0]], self.meta['htmlSha256'])
        parts[1]['mail']['AttachmentName'] = 'other.html'
        with self.assertRaises(ValueError):
            reassemble_parts(parts, self.meta['htmlSha256'])

    def test_current_invoke_has_connection_and_pins_second_batch(self):
        source = dict(properties=dict(parameters={}, activities=[dict(
            name='Prepare_Or_Stage_Gallery', type='TridentNotebook', policy={},
            typeProperties=dict(parameters={}))]))
        saved = copy.deepcopy(source)
        result = mail_pipeline_definition(source, workspace_id='dev-workspace',
            helper_id='mail-helper', connection_id='existing-fabric-connection')
        self.assertEqual(source, saved)
        self.assertFalse(result['properties']['parameters']['SEND_EMAIL_TEST']['defaultValue'])
        activities = result['properties']['activities']
        self.assertIn('.batchId', activities[1]['typeProperties']['parameters']['BATCH_ID']['value']['value'])
        invoke = activities[2]['typeProperties']['ifTrueActivities'][0]
        self.assertEqual(invoke['type'], 'InvokePipeline')
        self.assertEqual(invoke['externalReferences']['connection'], 'existing-fabric-connection')
        self.assertEqual(invoke['typeProperties']['pipelineId'], 'mail-helper')
        self.assertEqual(invoke['policy']['retry'], 0)


if __name__ == '__main__':
    unittest.main()
