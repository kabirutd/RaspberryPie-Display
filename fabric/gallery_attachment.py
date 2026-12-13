"""Compact a self-contained PNG gallery without changing decoded image pixels."""
import base64
import hashlib
import io
import re


def compact_gallery(payload, *, expected_count=6, max_base64_bytes=2_600_000):
    from PIL import Image

    evidence = []

    def convert(match):
        original = base64.b64decode(match.group(1), validate=True)
        with Image.open(io.BytesIO(original)) as image:
            if image.format != 'PNG':
                raise ValueError('Expected an original PNG slide')
            rgba = image.convert('RGBA')
            target = io.BytesIO()
            rgba.save(target, format='WEBP', lossless=True, exact=True, method=6)
            encoded = target.getvalue()
            with Image.open(io.BytesIO(encoded)) as decoded:
                if decoded.size != rgba.size or decoded.convert('RGBA').tobytes() != rgba.tobytes():
                    raise ValueError('Lossless slide pixel validation failed')
            evidence.append(dict(pngBytes=len(original), webpBytes=len(encoded),
                                 pixelsMatch=True, width=rgba.width, height=rgba.height))
        return 'data:image/webp;base64,' + base64.b64encode(encoded).decode('ascii')

    compact = re.sub(r'data:image/png;base64,([A-Za-z0-9+/=]+)', convert,
                     payload.decode('utf-8')).encode('utf-8')
    if len(evidence) != expected_count:
        raise ValueError('Unexpected embedded PNG count')
    if len(base64.b64encode(compact)) > max_base64_bytes:
        raise ValueError('Lossless gallery exceeds the bounded Fabric mail transport budget')
    return compact, dict(method='lossless-webp', sourceHtmlSha256=hashlib.sha256(payload).hexdigest(),
                         compactHtmlSha256=hashlib.sha256(compact).hexdigest(),
                         originalBytes=len(payload), compactBytes=len(compact), images=evidence)
