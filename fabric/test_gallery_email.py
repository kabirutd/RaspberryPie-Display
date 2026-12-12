"""No email is sent: transport calls use fake responses only."""
import hashlib
import unittest
from email.parser import BytesParser
from email.policy import default

from gallery_email import GraphEmail, prepare_email
from build_sharepoint_gallery import DEFAULTS, RUNTIME, pipeline
from test_sharepoint_gallery import Response, Session


def fixture(payload=b'<html><body>PRIVATE TEST SNAPSHOT</body></html>'):
    metadata = dict(htmlSha256=hashlib.sha256(payload).hexdigest(), filename='gallery-test.html',
                    dateCentral='2026-12-12', generatedCentral='2026-12-12T08:01:00-06:00',
                    freshnessStatus='Approved export warning: final_stale_fallback', imageCount=6)
    config = dict(mode='attachment', sender='sender@example.com', recipients=['reader@example.com'],
                  approvedRecipients=['reader@example.com'])
    return payload, metadata, config


class Checkpoint:
    def __init__(self): self.rows = {}
    def claim(self, key, value):
        if key in self.rows: return False
        self.rows[key] = value.copy()
        return True
    def save(self, key, value): self.rows[key] = value.copy()


class EmailTests(unittest.TestCase):
    def test_mime_attachment_matches_exact_gallery_and_warns(self):
        payload, metadata, config = fixture()
        plan = prepare_email(payload, metadata, config)
        msg = BytesParser(policy=default).parsebytes(plan['mime'])
        self.assertEqual(next(msg.iter_attachments()).get_payload(decode=True), payload)
        self.assertIn('final_stale_fallback', msg.get_body(preferencelist=('plain',)).get_content())
        self.assertNotIn('<script', msg.get_body(preferencelist=('plain',)).get_content())
        self.assertEqual(plan['deliveryKey'], prepare_email(payload, metadata, config)['deliveryKey'])

    def test_disabled_transport_does_not_touch_token_checkpoint_or_network(self):
        def forbidden(): raise AssertionError('Token provider must not run')
        client = GraphEmail(forbidden, None)
        self.assertEqual(client.submit(None), dict(status='EmailDisabled', sent=False))

    def test_notebook_and_pipeline_defaults_are_locked_off(self):
        self.assertFalse(DEFAULTS['EMAIL_SENDING_ENABLED'])
        self.assertFalse(DEFAULTS['EMAIL_PREPARE_PREVIEW'])
        self.assertIn('Email sending is locked off', RUNTIME)
        self.assertNotIn('.submit(', RUNTIME)
        params = pipeline()['properties']['parameters']
        self.assertEqual(params['EMAIL_CONFIG_JSON']['type'], 'String')
        self.assertFalse(params['EMAIL_SENDING_ENABLED']['defaultValue'])

    def test_unapproved_recipient_and_header_injection_block(self):
        payload, metadata, config = fixture()
        for change in ({'recipients': ['other@example.com']}, {'subject': 'Title\r\nBcc: thief@example.com'},
                       {'sender': 'sender@example.com\nX: y'}):
            with self.assertRaises(ValueError):
                prepare_email(payload, metadata, {**config, **change})

    def test_corrupt_attachment_and_size_limit_block(self):
        payload, metadata, config = fixture()
        with self.assertRaises(ValueError): prepare_email(payload+b'wrong', metadata, config)
        with self.assertRaises(ValueError): prepare_email(payload, metadata, {**config, 'maxMimeBytes': 5})

    def test_link_requires_private_accepted_page_and_has_no_attachment(self):
        payload, metadata, config = fixture()
        config.update(mode='link', galleryUrl='https://vinsonprocess.sharepoint.com/sites/Test/SitePages/gallery.html')
        with self.assertRaises(ValueError): prepare_email(payload, metadata, config)
        config['publicationAccepted'] = True
        plan = prepare_email(payload, metadata, config)
        self.assertIsNone(plan['attachment'])
        self.assertIn(config['galleryUrl'], plan['body'])
        config['galleryUrl'] = 'https://other.example/gallery.html'
        with self.assertRaises(ValueError): prepare_email(payload, metadata, config)

    def test_small_attachment_and_server_acceptance_are_not_delivery(self):
        plan = prepare_email(*fixture())
        session = Session([Response(201, {'id': 'draft'}), Response(201), Response(202)])
        checkpoint = Checkpoint()
        result = GraphEmail(lambda:'TEST', checkpoint, enabled=True, session=session).submit(plan)
        self.assertEqual(result['status'], 'SubmittedToGraph')
        self.assertTrue(result['serverAccepted'])
        self.assertFalse(result['sent'])
        with self.assertRaisesRegex(RuntimeError, 'already claimed'):
            GraphEmail(lambda:'TEST', checkpoint, enabled=True, session=session).submit(plan)
        self.assertEqual(len(session.calls), 3)

    def test_large_html_uses_chunked_attachment_without_forwarding_bearer(self):
        plan = prepare_email(*fixture(b'<html>'+b'x'*4_400_000+b'</html>'))
        session = Session([Response(201, {'id':'draft'}),
            Response(201, {'uploadUrl':'https://outlook.office.com/upload'}),
            Response(200), Response(201), Response(202)])
        result = GraphEmail(lambda:'TEST', Checkpoint(), enabled=True, session=session).submit(plan)
        self.assertEqual(result['status'], 'SubmittedToGraph')
        self.assertIn('/attachments/createUploadSession', session.calls[1][1])
        for call in session.calls[2:4]: self.assertNotIn('Authorization', call[2]['headers'])

    def test_ambiguous_send_blocks_repeat(self):
        plan = prepare_email(*fixture())
        session = Session([Response(201, {'id':'draft'}), Response(201), TimeoutError('do not expose')])
        checkpoint = Checkpoint()
        client = GraphEmail(lambda:'TEST', checkpoint, enabled=True, session=session)
        with self.assertRaisesRegex(RuntimeError, 'unresolved'): client.submit(plan)
        self.assertEqual(checkpoint.rows[plan['deliveryKey']]['status'], 'NeedsReconciliation')
        with self.assertRaisesRegex(RuntimeError, 'already claimed'): client.submit(plan)
        self.assertEqual(len(session.calls), 3)


if __name__ == '__main__': unittest.main()
