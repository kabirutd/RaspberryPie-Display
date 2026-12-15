"""The live email distinguishes online snapshots from local HTML viewing."""
import hashlib
import unittest

from gallery_delivery_email import prepare_delivery
from test_gallery_mail_sender import synthetic_gallery


class EmailWordingTests(unittest.TestCase):
    def setUp(self):
        self.payload, _ = synthetic_gallery()
        self.meta = dict(batchId='20261214T151630Z-test', imageCount=6,
                         htmlSha256=hashlib.sha256(self.payload).hexdigest())
        self.config = dict(enabled=True, mode='both', recipients=['owner@vinsonprocess.com'],
                           approvedRecipients=['owner@vinsonprocess.com'],
                           sitePagesUrl='https://vinsonprocess.sharepoint.com/sites/DigitalSolutions-MicrsoftFabric2/SitePages')

    def test_both_links_keep_their_targets_and_explain_the_difference(self):
        _, envelope, evidence = prepare_delivery(self.payload, self.meta, self.config)
        body = envelope['content'][0]['value']
        self.assertIn('View the snapshot from this email', body)
        self.assertIn('View the latest published gallery', body)
        self.assertIn('specific report snapshot sent in this email', body)
        self.assertIn('Both online links require approved SharePoint access', body)
        self.assertIn('href="' + evidence['archiveUrl'] + '"', body)
        self.assertIn('href="' + evidence['latestUrl'] + '"', body)
        self.assertIn('Local viewing needs no SharePoint access, Power BI sign-in, or internet connection', body)
        self.assertIn('Downloading a file from SharePoint still requires access first', body)
        self.assertEqual(evidence['emailBodySha256'], hashlib.sha256(body.encode()).hexdigest())
        self.assertEqual(evidence['deliveryKey'], prepare_delivery(self.payload, self.meta, self.config)[2]['deliveryKey'])

    def test_link_only_does_not_claim_an_attachment(self):
        _, envelope, _ = prepare_delivery(self.payload, self.meta, dict(self.config, mode='link'))
        self.assertNotIn('attachments', envelope)
        self.assertNotIn('View offline', envelope['content'][0]['value'])
        self.assertIn('Both online links require', envelope['content'][0]['value'])

    def test_attachment_only_does_not_offer_online_links(self):
        _, envelope, _ = prepare_delivery(self.payload, self.meta, dict(self.config, mode='attachment'))
        self.assertIn('Local viewing needs no SharePoint access', envelope['content'][0]['value'])
        self.assertNotIn('<a href=', envelope['content'][0]['value'])
        self.assertEqual(len(envelope['attachments']), 1)


if __name__ == '__main__':
    unittest.main()
