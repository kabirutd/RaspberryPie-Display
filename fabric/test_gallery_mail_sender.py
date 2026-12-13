import base64
import hashlib
import io
import json
import struct
import unittest
import zlib
from types import SimpleNamespace
from unittest.mock import Mock

from gallery_attachment import compact_gallery
from gallery_mail_sender import prepare_sender, submit_sender


def synthetic_gallery():
    def chunk(name, data):
        return struct.pack('>I', len(data)) + name + data + struct.pack('>I', zlib.crc32(name + data))
    width, height = 32, 20
    pixels = b'\x10\x20\x30\xff' * width
    png = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 6, 0, 0, 0))
    png += chunk(b'IDAT', zlib.compress((b'\x00' + pixels) * height)) + chunk(b'IEND', b'')
    uri = 'data:image/png;base64,' + base64.b64encode(png).decode()
    return ('<html>' + ''.join('<img src="' + uri + '">' for _ in range(6)) + '</html>').encode(), png


class GalleryMailSenderTests(unittest.TestCase):
    def setUp(self):
        self.payload, self.png = synthetic_gallery()
        self.meta = dict(batchId='batch-1', imageCount=6, filename='gallery.html',
                         htmlSha256=hashlib.sha256(self.payload).hexdigest())
        self.config = dict(recipients=['owner@example.com'], approvedRecipients=['owner@example.com'])

    def test_lossless_six_slide_round_trip(self):
        from PIL import Image
        compact, evidence = compact_gallery(self.payload)
        self.assertEqual(len(evidence['images']), 6)
        self.assertTrue(all(x['pixelsMatch'] for x in evidence['images']))
        self.assertEqual(compact.count(b'data:image/webp;base64,'), 6)
        with Image.open(io.BytesIO(self.png)) as image:
            self.assertEqual((image.width, image.height), (32, 20))

    def test_mismatched_stored_hash_blocks_preparation(self):
        with self.assertRaisesRegex(ValueError, 'Stored gallery hash'):
            prepare_sender(b'changed', self.meta, self.config, approved_recipient='owner@example.com')

    def test_preparation_produces_self_only_attachment(self):
        compact, body, evidence = prepare_sender(self.payload, self.meta, self.config,
                                                approved_recipient='owner@example.com')
        self.assertEqual(body['personalizations'], [{'to': [{'email': 'owner@example.com'}]}])
        self.assertEqual(base64.b64decode(body['attachments'][0]['content']), compact)
        self.assertEqual(evidence['attachmentSha256'], hashlib.sha256(compact).hexdigest())

    def test_no_send_never_calls_transport(self):
        transport = Mock()
        result = submit_sender({}, '', session=transport)
        self.assertFalse(result['sent'])
        transport.post.assert_not_called()

    def test_enabled_send_uses_fixed_endpoint_without_redirects(self):
        transport = Mock()
        transport.post.return_value = SimpleNamespace(status_code=202)
        self.assertTrue(submit_sender({}, 'synthetic-test-key', enabled=True, session=transport)['sent'])
        args, kwargs = transport.post.call_args
        self.assertEqual(args[0], 'https://api.sendgrid.com/v3/mail/send')
        self.assertFalse(kwargs['allow_redirects'])
        self.assertEqual(transport.post.call_count, 1)

    def test_network_exception_does_not_expose_credential(self):
        transport = Mock()
        transport.post.side_effect = RuntimeError('synthetic-test-key')
        with self.assertRaises(RuntimeError) as error:
            submit_sender({}, 'synthetic-test-key', enabled=True, session=transport)
        self.assertNotIn('synthetic-test-key', str(error.exception))

    def test_small_budget_or_missing_slide_is_rejected(self):
        with self.assertRaises(ValueError):
            compact_gallery(self.payload, max_base64_bytes=1)
        with self.assertRaises(ValueError):
            compact_gallery(self.payload, expected_count=7)


if __name__ == '__main__':
    unittest.main()
