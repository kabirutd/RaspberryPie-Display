"""Generate separate, undeployed gallery notebook/pipeline release candidates."""
import json
from pathlib import Path

HERE = Path(__file__).parent
DEFAULTS = {
    "ENVIRONMENT": "dev", "SOURCE_ENVIRONMENT": "prod", "BATCH_ID": "",
    "RESOLVE_LATEST_BATCH": True, "SOURCE_WAIT_SECONDS": 0, "SOURCE_POLL_SECONDS": 30,
    "SOURCE_WORKSPACE_ID": "", "SOURCE_LAKEHOUSE_ID": "",
    "SOURCE_FILES_PATH": "Files/TV-Display",
    "OUTPUT_WORKSPACE_ID": "", "OUTPUT_LAKEHOUSE_ID": "",
    "OUTPUT_FILES_PATH": "Files/TV-Display/gallery-automation-dev",
    "EXPECTED_IMAGE_COUNT": 0, "SLIDE_SECONDS": 20,
    "GALLERY_IMAGES_JSON": "null",
    "GALLERY_TITLE": "Power BI Report Snapshots — Operations",
    "SNAPSHOT_PROFILE_PATH": "",
    "WARNING_HOURS": 36, "ALLOW_WARNING_BATCH": False,
    "DRY_RUN": True, "WRITE_OUTPUT": False,
    "TARGET_CONFIG_JSON": "{}", "AUTH_MODE": "disabled",
    "EMAIL_PREPARE_PREVIEW": False, "EMAIL_SENDING_ENABLED": False,
    "EMAIL_CONFIG_JSON": "{}",
    "EMAIL_CONFIG_FILES_PATH": "",
    "RETURN_EMAIL_PAYLOAD": False, "EMAIL_PAYLOAD_PART": 0,
    "STAGE_CAROUSEL_IMAGES": False,
    "STAGE_LOSSLESS_HTML": False,
    "SHAREPOINT_HTML_FILENAME": "power-bi-gallery-latest.html",
}

RUNTIME = r'''import tempfile
import re
import uuid
from pathlib import Path
import notebookutils
from sharepoint_gallery import prepare, boolean, GraphStage, validate_target, resolve_latest_batch, parse_image_selection
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from gallery_email import prepare_email
from gallery_sendgrid import attachment_plan, transport_part
from gallery_attachment import compact_gallery
from gallery_filenames import archive_filename, publication_latest_filenames

def location(workspace, lakehouse, path):
    uuid.UUID(workspace)
    uuid.UUID(lakehouse)
    if not path.startswith('Files/') or any(p in ('', '.', '..') for p in path.split('/')) or chr(92) in path:
        raise ValueError('Unsafe OneLake path')
    return f'abfss://{workspace}@onelake.dfs.fabric.microsoft.com/{lakehouse}/{path}'

if ENVIRONMENT not in ('dev', 'prod'):
    raise ValueError('Explicit environment required')
if OUTPUT_FILES_PATH != 'Files/TV-Display/gallery-automation-' + ENVIRONMENT:
    raise ValueError('Writes must stay inside the isolated gallery environment root')
source = location(SOURCE_WORKSPACE_ID, SOURCE_LAKEHOUSE_ID, SOURCE_FILES_PATH)
output = location(OUTPUT_WORKSPACE_ID, OUTPUT_LAKEHOUSE_ID, OUTPUT_FILES_PATH)

snapshot_profile = None
if SNAPSHOT_PROFILE_PATH:
    from snapshot_profiles import validate_profile, profile_path, public_profile
    if SNAPSHOT_PROFILE_PATH != profile_path(ENVIRONMENT):
        raise ValueError('Snapshot profile must use its approved environment path')
    profile = validate_profile(json.loads(notebookutils.fs.head(
        location(OUTPUT_WORKSPACE_ID, OUTPUT_LAKEHOUSE_ID, SNAPSHOT_PROFILE_PATH), 65536)),
        environment=ENVIRONMENT)
    snapshot_profile = public_profile(profile)
    GALLERY_TITLE = profile['displayStem']
dry_run, write_output = boolean(DRY_RUN), boolean(WRITE_OUTPUT)
if boolean(EMAIL_SENDING_ENABLED):
    raise ValueError('Email sending is locked off in this release; no approved sender transport/checkpoint binding')
target = json.loads(TARGET_CONFIG_JSON)
if not dry_run or write_output:
    storage = target.get('approvedStorage', {}).get(ENVIRONMENT, {})
    actual = dict(workspaceId=OUTPUT_WORKSPACE_ID, lakehouseId=OUTPUT_LAKEHOUSE_ID,
                  filesPath=OUTPUT_FILES_PATH)
    if actual != storage:
        raise ValueError('Output storage differs from approved environment mapping')
    if ENVIRONMENT == 'prod' and actual == target.get('approvedStorage', {}).get('dev'):
        raise ValueError('Production cannot write dev storage')

class BatchReader:
    def read_bytes(self, relative):
        if relative.startswith('/') or chr(92) in relative or any(p in ('', '.', '..') for p in relative.split('/')):
            raise ValueError('Unsafe source-relative path')
        with tempfile.TemporaryDirectory() as folder:
            local = Path(folder) / 'artifact'
            if notebookutils.fs.cp(source + '/' + relative, local.as_uri(), False) is False:
                raise RuntimeError('Source read failed')
            if local.stat().st_size > 50 * 1024 * 1024:
                raise ValueError('Artifact exceeds limit')
            return local.read_bytes()
    def read_json(self, relative):
        return json.loads(self.read_bytes(relative).decode('utf-8-sig'))

reader = BatchReader()
business_date = datetime.now(timezone.utc).astimezone(ZoneInfo('America/Chicago')).date().isoformat()
resolved_batch = BATCH_ID
selection = parse_image_selection(GALLERY_IMAGES_JSON)
if not resolved_batch and boolean(RESOLVE_LATEST_BATCH):
    resolved_batch = resolve_latest_batch(reader, business_date=business_date,
        wait_seconds=int(SOURCE_WAIT_SECONDS), poll_seconds=int(SOURCE_POLL_SECONDS))
payload, result = prepare(reader, batch_id=resolved_batch,
    source_environment=SOURCE_ENVIRONMENT, expected_count=int(EXPECTED_IMAGE_COUNT),
    slide_seconds=int(SLIDE_SECONDS), warning_hours=int(WARNING_HOURS),
    allow_warning=ALLOW_WARNING_BATCH, image_names=selection, gallery_title=GALLERY_TITLE,
    snapshot_profile=snapshot_profile)
if boolean(RETURN_EMAIL_PAYLOAD):
    payload, compression = compact_gallery(payload, expected_count=result['imageCount'])
    previous_hash = result['htmlSha256']
    result.update(htmlSha256=compression['compactHtmlSha256'], htmlBytes=len(payload),
                  compression=compression)
    result['filename'] = result['filename'].replace(previous_hash[:12], result['htmlSha256'][:12])
# The native connector copies these validated files; the notebook does not read OAuth credentials.
carousel_images = []
if boolean(STAGE_CAROUSEL_IMAGES):
    if ENVIRONMENT not in ('dev', 'prod') or not write_output or AUTH_MODE != 'disabled':
        raise ValueError('Carousel staging is restricted to approved gallery output')
    if actual != storage:
        raise ValueError('Carousel storage mapping differs from approved environment target')
    from image_gallery import validate_batch
    verified_manifest, verified_images = validate_batch(reader, batch_id=result['batchId'],
        environment=SOURCE_ENVIRONMENT, expected_count=int(EXPECTED_IMAGE_COUNT))
    if selection is not None:
        by_name = {i['imageName'].lower(): i for i in verified_images}
        verified_images = [by_name[n.lower()] for n in selection]
    carousel_relative = OUTPUT_FILES_PATH.removeprefix('Files/') + '/browser-images/' + result['batchId'] + '/' + result['htmlSha256'] + '/images'
    carousel_root = output + '/browser-images/' + result['batchId'] + '/' + result['htmlSha256']
    notebookutils.fs.mkdirs(carousel_root + '/images')
    for position, image in enumerate(verified_images, 1):
        name = f"{position:02d}-" + image['imageName']
        digest = hashlib.sha256(image['payload']).hexdigest()
        with tempfile.TemporaryDirectory() as folder:
            staged, checked = Path(folder)/name, Path(folder)/'readback.png'
            staged.write_bytes(image['payload'])
            target_file = carousel_root + '/images/' + name
            if not notebookutils.fs.exists(target_file):
                if notebookutils.fs.cp(staged.as_uri(), target_file, False) is False:
                    raise RuntimeError('Carousel PNG staging failed')
            if notebookutils.fs.cp(target_file, checked.as_uri(), False) is False:
                raise RuntimeError('Carousel PNG read-back failed')
            if hashlib.sha256(checked.read_bytes()).hexdigest() != digest:
                raise RuntimeError('Carousel PNG read-back hash mismatch')
        carousel_images.append(dict(name=name,sha256=digest,bytes=len(image['payload'])))
    notebookutils.fs.put(carousel_root + '/staged.json', json.dumps(dict(batchId=result['batchId'],images=carousel_images)),True)
    result['carouselImagesPath'] = carousel_relative
    result['carouselImageCount'] = len(carousel_images)
# Prepare a lossless, self-contained HTML file for native SharePoint Copy.
lossless_reference = {}
if boolean(STAGE_LOSSLESS_HTML):
    if ENVIRONMENT not in ('dev', 'prod') or not write_output or AUTH_MODE != 'disabled' or boolean(RETURN_EMAIL_PAYLOAD):
        raise ValueError('Native HTML staging requires approved gallery file output, with mail payload transport off')
    if actual != storage:
        raise ValueError('Lossless HTML storage differs from approved environment target')
    if not re.fullmatch(r'power-bi-gallery-[A-Za-z0-9_-]{1,120}\.html', SHAREPOINT_HTML_FILENAME):
        raise ValueError('Invalid dev HTML filename')
    lossless_payload, lossless_evidence = compact_gallery(payload, expected_count=result['imageCount'], max_base64_bytes=12_600_000)
    if len(lossless_payload) > 9_000_000:
        raise ValueError('Lossless SharePoint HTML exceeds the 9 MB file budget')
    lossless_hash = hashlib.sha256(lossless_payload).hexdigest()
    lossless_destination = output + '/' + result['batchId'] + '/' + lossless_hash
    notebookutils.fs.mkdirs(lossless_destination)
    with tempfile.TemporaryDirectory() as folder:
        saved, checked = Path(folder)/'index.html', Path(folder)/'readback.html'
        saved.write_bytes(lossless_payload)
        if not notebookutils.fs.exists(lossless_destination + '/index.html'):
            if notebookutils.fs.cp(saved.as_uri(), lossless_destination + '/index.html', False) is False:
                raise RuntimeError('Lossless HTML write failed')
        if notebookutils.fs.cp(lossless_destination + '/index.html', checked.as_uri(), False) is False:
            raise RuntimeError('Lossless HTML read-back failed')
        if hashlib.sha256(checked.read_bytes()).hexdigest() != lossless_hash:
            raise RuntimeError('Lossless HTML hash mismatch')
    primary_latest, legacy_latest = publication_latest_filenames(result, SHAREPOINT_HTML_FILENAME)
    lossless_reference = dict(losslessHtmlPath=OUTPUT_FILES_PATH.removeprefix('Files/') + '/' + result['batchId'] + '/' + lossless_hash,
        losslessHtmlSha256=lossless_hash, losslessHtmlBytes=len(lossless_payload),
        losslessArchiveFilename=archive_filename(result),
        losslessLatestFilename=primary_latest,
        losslessLegacyLatestFilename=legacy_latest)
    notebookutils.fs.put(lossless_destination + '/lossless-staged.json',
        json.dumps(dict(batchId=result['batchId'], **lossless_reference, compression=lossless_evidence)),True)
email_preview = None
if boolean(EMAIL_PREPARE_PREVIEW):
    email_config = json.loads(EMAIL_CONFIG_JSON)
    if EMAIL_CONFIG_FILES_PATH:
        prefix = OUTPUT_FILES_PATH + '/config/'
        if not EMAIL_CONFIG_FILES_PATH.startswith(prefix) or not re.fullmatch(r'[A-Za-z0-9_.-]+\.json', EMAIL_CONFIG_FILES_PATH[len(prefix):]):
            raise ValueError('Email JSON must stay inside the isolated gallery config folder')
        config_location = location(OUTPUT_WORKSPACE_ID, OUTPUT_LAKEHOUSE_ID, EMAIL_CONFIG_FILES_PATH)
        email_config = json.loads(notebookutils.fs.head(config_location, 65536))
    email_preview = prepare_email(payload, result, email_config)
result['emailStatus'] = 'EmailPreviewOnly' if email_preview else 'EmailDisabled'
if not dry_run:
    if not write_output:
        raise ValueError('Live staging requires private checkpoint output')
    if AUTH_MODE != 'notebook_graph_experimental':
        raise ValueError('No approved Graph token provider selected')
    target['environment'] = ENVIRONMENT
    validate_target(target)
    # Experimental until the actual execution identity and Graph grant pass dev testing.
    publisher = GraphStage(target, lambda: notebookutils.credentials.getToken('https://graph.microsoft.com/'))
    result = publisher.stage(payload, result)
else:
    result.update(status='DryRunPrepared', publicationAccepted=False, latestChanged=False)

if write_output:
    destination = output + '/' + result['batchId'] + '/' + result['htmlSha256']
    notebookutils.fs.mkdirs(destination)
    with tempfile.TemporaryDirectory() as folder:
        page, readback = Path(folder) / 'index.html', Path(folder) / 'readback.html'
        page.write_bytes(payload)
        if not notebookutils.fs.exists(destination + '/index.html'):
            if notebookutils.fs.cp(page.as_uri(), destination + '/index.html', False) is False:
                raise RuntimeError('Private gallery write failed')
        if notebookutils.fs.cp(destination + '/index.html', readback.as_uri(), False) is False:
            raise RuntimeError('Private gallery read-back failed')
        if hashlib.sha256(readback.read_bytes()).hexdigest() != result['htmlSha256']:
            raise RuntimeError('Private gallery hash mismatch')
    checkpoint = destination + '/attempt-' + uuid.uuid4().hex + '.json'
    if email_preview:
        with tempfile.TemporaryDirectory() as folder:
            preview = Path(folder) / 'email-preview.eml'
            preview.write_bytes(email_preview['mime'])
            preview_path = destination + '/email-preview-' + email_preview['deliveryKey'] + '.eml'
            if not notebookutils.fs.exists(preview_path):
                if notebookutils.fs.cp(preview.as_uri(), preview_path, False) is False:
                    raise RuntimeError('Private email preview write failed')
    if notebookutils.fs.put(checkpoint, json.dumps(result, indent=2), False) is False:
        raise RuntimeError('Private checkpoint write failed; reconcile target before rerun')
# Attachment transport is opt-in; all containing activity inputs/outputs must be secured.
response = {k: result[k] for k in
    ('status', 'batchId', 'imageCount', 'htmlSha256', 'publicationAccepted', 'latestChanged', 'emailStatus')}
if carousel_images:
    response.update(carouselImagesPath=result['carouselImagesPath'],carouselImageCount=result['carouselImageCount'], carouselImages=carousel_images)
if boolean(RETURN_EMAIL_PAYLOAD):
    if not email_preview:
        raise ValueError('Mail transport requires a validated self-only email configuration')
    plan = attachment_plan(payload, result, email_config,
                           approved_recipient='mohammad.kabir@vinsonprocess.com')
    response['mail'] = plan
response.update(lossless_reference)
encoded_response = json.dumps(response)
if len(encoded_response.encode()) > 3500000:
    raise ValueError('Mail result exceeds the isolated dev exit budget')
notebookutils.notebook.exit(encoded_response)
'''


def notebook():
    def code(source, metadata=None):
        return dict(cell_type="code", metadata=metadata or {}, execution_count=None,
                    outputs=[], source=source.splitlines(keepends=True))
    cells = [dict(cell_type="markdown", metadata={}, source=[
        "# SharePoint gallery automation — undeployed release candidate\n",
        "Default: dry-run, no writes. Resolve today's completed batch or supply an exact ID; separate from TV delivery.\n",
        "Live upload requires approved mappings/authentication and can publish in Site Pages. It does not accept a page or switch Latest.\n"]),
        code("".join(f"{k} = {v!r}\n" for k, v in DEFAULTS.items()), {"tags": ["parameters"]})]
    modules = "import sys, types, json, hashlib\n"
    for name in ("snapshot_profiles", "gallery_filenames", "image_gallery", "sharepoint_gallery", "gallery_email", "gallery_sendgrid", "gallery_attachment"):
        source = (HERE / (name + ".py")).read_text(encoding="utf-8")
        modules += (f"module = types.ModuleType({name!r})\n"
                    f"sys.modules[{name!r}] = module\n"
                    f"exec(compile({source!r}, {name + '.py'!r}, 'exec'), module.__dict__)\n")
    cells.extend([code(modules), code(RUNTIME)])
    return dict(nbformat=4, nbformat_minor=5, cells=cells,
                metadata={"kernelspec": {"display_name": "Synapse PySpark", "language": "python", "name": "synapse_pyspark"},
                          "language_info": {"name": "python"}})


def pipeline():
    booleans = {k for k, v in DEFAULTS.items() if isinstance(v, bool)}
    integers = {k for k, v in DEFAULTS.items() if type(v) is int}
    parameters = {k: {"type": "Bool" if k in booleans else "Int" if k in integers else "String", "defaultValue": v}
                  for k, v in DEFAULTS.items()}
    notebook_params = {k: {"type": "bool" if k in booleans else "int" if k in integers else "string",
        "value": {"type": "Expression", "value": (
            "@string(pipeline().parameters." + k + ")" if k.endswith("_JSON")
            else "@pipeline().parameters." + k)}} for k in DEFAULTS}
    from gallery_manifest_pipeline import SELECTION_EXPRESSION
    notebook_params['GALLERY_IMAGES_JSON']['value']['value'] = SELECTION_EXPRESSION
    activity = dict(name="Prepare_Or_Stage_Gallery", type="TridentNotebook", dependsOn=[],
        policy=dict(timeout="0.00:20:00", retry=0, secureInput=True, secureOutput=True),
        typeProperties=dict(notebookId="__GALLERY_NOTEBOOK_ID__", workspaceId="__GALLERY_WORKSPACE_ID__",
                            parameters=notebook_params))
    alerts = []
    for name, recipient, dependency, condition in (
            ("Gallery_Failed_Watchdog", "WATCHDOG_EMAIL", activity["name"], "Failed"),
            ("Gallery_Failed_Owner", "OWNER_EMAIL", "Gallery_Failed_Watchdog", "Completed")):
        alerts.append(dict(name=name, type="InvokePipeline",
            dependsOn=[dict(activity=dependency, dependencyConditions=[condition])],
            policy=dict(secureInput=True, secureOutput=True),
            typeProperties=dict(workspaceId="__EMAIL_WORKSPACE_ID__", pipelineId="__EMAIL_PIPELINE_ID__",
                waitOnCompletion=True, parameters={
                    "ToEmail": {"type": "Expression", "value": "@pipeline().parameters." + recipient},
                    "Subject": "SharePoint gallery preparation/staging failed",
                    "HtmlBody": {"type": "Expression", "value": "@concat('Gallery run ', pipeline().RunId, ' failed. TV delivery is independent. Review private run history.')"}})))
    parameters.update(WATCHDOG_EMAIL=dict(type="String", defaultValue=""),
                      OWNER_EMAIL=dict(type="String", defaultValue=""))
    fail = dict(name="Gallery_Failure_Propagate", type="Fail",
        dependsOn=[dict(activity="Gallery_Failed_Owner", dependencyConditions=["Completed"])],
        typeProperties=dict(errorCode="GALLERY_FAILED", message="Gallery failed; inspect private run history. TV pipeline unchanged."))
    return {"properties": {"description": "UNDEPLOYED separate gallery candidate. No schedule or TV references. Upload may publish; page acceptance remains separate.",
                           "parameters": parameters, "activities": [activity, *alerts, fail]}}


if __name__ == "__main__":
    for name, data in (("NB_SharePoint_Gallery_Automation.ipynb", notebook()),
                       ("PL_SharePoint_Gallery_Automation.template.json", pipeline())):
        (HERE / name).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
