"""Build an isolated, manually run Fabric gallery pilot notebook."""
import json
from pathlib import Path

HERE = Path(__file__).parent
DEFAULTS = dict(SOURCE_WORKSPACE_ID="", SOURCE_LAKEHOUSE_ID="", SOURCE_ENVIRONMENT="prod",
                SOURCE_FILES_PATH="Files/TV-Display", BATCH_ID="",
                OUTPUT_WORKSPACE_ID="", OUTPUT_LAKEHOUSE_ID="",
                OUTPUT_FILES_PATH="Files/TV-Display/gallery-pilot",
                EXPECTED_IMAGE_COUNT=6, SLIDE_SECONDS=20, WARNING_HOURS=36,
                WRITE_OUTPUT=False, SHOW_NOTEBOOK_PREVIEW=False)
RUNTIME = '''import tempfile
import uuid
from pathlib import Path, PurePosixPath
import notebookutils

def location(ws, lh, path):
    if not all(re.fullmatch(r"[a-fA-F0-9-]{36}", x) for x in (ws, lh)):
        raise ValueError("Supply approved workspace and lakehouse IDs")
    if not path.startswith("Files/") or any(x in (".", "..") for x in path.split("/")) or "\\\\" in path:
        raise ValueError("Invalid Files path")
    return f"abfss://{ws}@onelake.dfs.fabric.microsoft.com/{lh}/{path.rstrip('/')}"

source_root = location(SOURCE_WORKSPACE_ID, SOURCE_LAKEHOUSE_ID, SOURCE_FILES_PATH)
output_root = location(OUTPUT_WORKSPACE_ID, OUTPUT_LAKEHOUSE_ID, OUTPUT_FILES_PATH)
if OUTPUT_FILES_PATH.rstrip('/') != 'Files/TV-Display/gallery-pilot':
    raise ValueError('Pilot writes are restricted to Files/TV-Display/gallery-pilot')
if not isinstance(WRITE_OUTPUT, bool) or not isinstance(SHOW_NOTEBOOK_PREVIEW, bool):
    raise ValueError('Write and preview flags must be Boolean')

class ReadOnlyBatch:
    def read_bytes(self, relative):
        if relative.startswith('/') or any(x in ('', '.', '..') for x in relative.split('/')):
            raise ValueError('Unsafe source path')
        with tempfile.TemporaryDirectory() as folder:
            local = Path(folder) / 'artifact'
            if notebookutils.fs.cp(source_root + '/' + relative, local.as_uri(), False) is False:
                raise RuntimeError('OneLake read failed')
            if local.stat().st_size > 50 * 1024 * 1024:
                raise ValueError('Artifact too large')
            return local.read_bytes()
    def read_json(self, relative):
        return json.loads(self.read_bytes(relative).decode('utf-8-sig'))

manifest, images = validate_batch(ReadOnlyBatch(), batch_id=BATCH_ID,
    environment=SOURCE_ENVIRONMENT, expected_count=int(EXPECTED_IMAGE_COUNT))
gallery = render_gallery(manifest, images, slide_seconds=int(SLIDE_SECONDS), warning_hours=int(WARNING_HOURS))
payload = gallery.encode('utf-8')
gallery_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8]
result = dict(status='Validated', batchId=manifest['runId'], imageCount=len(images),
    exportedAtUtc=manifest['exportedAtUtc'], htmlBytes=len(payload),
    htmlSha256=hashlib.sha256(payload).hexdigest(), wroteOutput=False,
    sourceEnvironment=SOURCE_ENVIRONMENT, generatedAtUtc=datetime.now(timezone.utc).isoformat(),
    images=[{k: image[k] for k in ('imageName', 'sha256', 'bytes', 'width', 'height')} for image in images],
    freshness=manifest.get('freshness', {}))
if WRITE_OUTPUT:
    destination = output_root + '/' + gallery_id
    if notebookutils.fs.exists(destination):
        raise RuntimeError('Pilot output already exists; no overwrite allowed')
    notebookutils.fs.mkdirs(destination)
    with tempfile.TemporaryDirectory() as folder:
        page = Path(folder) / 'index.html'
        page.write_bytes(payload)
        if notebookutils.fs.cp(page.as_uri(), destination + '/index.html', False) is False:
            raise RuntimeError('Gallery write failed')
        check = Path(folder) / 'readback.html'
        if notebookutils.fs.cp(destination + '/index.html', check.as_uri(), False) is False:
            raise RuntimeError('Gallery read-back failed')
        if hashlib.sha256(check.read_bytes()).hexdigest() != result['htmlSha256']:
            raise RuntimeError('Gallery hash mismatch')
    result.update(status='Succeeded', wroteOutput=True,
                  outputFilesPath=OUTPUT_FILES_PATH + '/' + gallery_id,
                  htmlPath=OUTPUT_FILES_PATH + '/' + gallery_id + '/index.html')
    if notebookutils.fs.put(destination + '/validation.json', json.dumps(result, indent=2), False) is False:
        raise RuntimeError('Evidence write failed')
    if notebookutils.fs.put(destination + '/_READY.json', json.dumps(dict(status='Succeeded',
            batchId=manifest['runId'], htmlSha256=result['htmlSha256'])), False) is False:
        raise RuntimeError('Ready marker write failed')
print(json.dumps(result, indent=2))
if SHOW_NOTEBOOK_PREVIEW:
    displayHTML(gallery)
'''

def build(defaults=None):
    params = {**DEFAULTS, **(defaults or {})}
    cells = [dict(cell_type='markdown', metadata={}, source=[
        '# Isolated Power BI image gallery pilot\n',
        'Read one completed batch; validate all images; write only a new gallery-pilot folder.\n',
        'No source writes, exports, TV delivery, email, cleanup, or schedule. Download index.html to use the slider.\n']),
        dict(cell_type='code', metadata={'tags':['parameters']}, execution_count=None, outputs=[],
             source=[f'{k} = {v!r}\n' for k,v in params.items()]),
        dict(cell_type='code', metadata={}, execution_count=None, outputs=[],
             source=(HERE/'image_gallery.py').read_text(encoding='utf-8').splitlines(keepends=True)),
        dict(cell_type='code', metadata={}, execution_count=None, outputs=[], source=RUNTIME.splitlines(keepends=True))]
    return dict(nbformat=4, nbformat_minor=5, metadata={
        'kernelspec':{'display_name':'Synapse PySpark','language':'python','name':'synapse_pyspark'},
        'language_info':{'name':'python'}}, cells=cells)

if __name__ == '__main__':
    (HERE/'NB_TV_Image_Gallery_Pilot.ipynb').write_text(json.dumps(build(),indent=2)+'\n',encoding='utf-8')
