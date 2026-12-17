"""Generate a configurable gallery sender; transport stays off by default."""
import json
from pathlib import Path

HERE = Path(__file__).parent
PARAMETERS = dict(ENVIRONMENT='dev', WORKSPACE_ID='', LAKEHOUSE_ID='', BATCH_ID='',
                  HTML_SHA256='', PUBLICATION_CONFIRMED=False, SEND_ENABLED=False,
                  SENDGRID_API_KEY='')
RUNTIME = r'''import hashlib,json,re,tempfile
from pathlib import Path
import notebookutils
from gallery_delivery_email import prepare_delivery
from gallery_mail_sender import submit_sender

storage = {
    'dev': ('6b0aa155-8df2-4c63-b7f5-4480e7126d9b','8c4f1204-7d92-4e8c-a705-7283a4be4bb5'),
    'prod': ('1c4fa557-f851-45a5-9cb1-9265902af95a','0aa31311-c887-4f14-9a9a-dbc1b2830c16'),
}
if ENVIRONMENT not in storage or (WORKSPACE_ID, LAKEHOUSE_ID) != storage[ENVIRONMENT]:
    raise ValueError('Email storage differs from the approved environment mapping')
if type(SEND_ENABLED) is not bool or type(PUBLICATION_CONFIRMED) is not bool:
    raise ValueError('Email control flags must be Boolean')
if not PUBLICATION_CONFIRMED:
    raise ValueError('Gallery email requires successful SharePoint publication')
if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', BATCH_ID) or not re.fullmatch(r'[a-f0-9]{64}', HTML_SHA256):
    raise ValueError('Invalid exact gallery reference')
root=f'abfss://{WORKSPACE_ID}@onelake.dfs.fabric.microsoft.com/{LAKEHOUSE_ID}/Files/TV-Display/gallery-automation-{ENVIRONMENT}'
with tempfile.TemporaryDirectory() as folder:
    page=Path(folder)/'index.html'
    if notebookutils.fs.cp(root+'/'+BATCH_ID+'/'+HTML_SHA256+'/index.html',page.as_uri(),False) is False:
        raise RuntimeError('Gallery read failed')
    payload=page.read_bytes()
config=json.loads(notebookutils.fs.head(root+'/config/email.'+ENVIRONMENT+'.json',65536))
gallery_data=json.loads(re.search(r'<script id="gallery-data" type="application/json">(.*?)</script>',payload.decode(),re.S).group(1))
compact,body,evidence=prepare_delivery(payload,dict(batchId=BATCH_ID,htmlSha256=HTML_SHA256,
    imageCount=len(gallery_data['slides']),exportedAtUtc=gallery_data['generated'],
    galleryTitle=gallery_data.get('galleryTitle','Power BI Report Snapshots — Operations'),
    snapshotProfile=gallery_data.get('snapshotProfile')),config)
checkpoint=root+'/config/mail-daily-'+evidence['deliveryKey']+'.json'
enabled=SEND_ENABLED and config.get('enabled',False)
if enabled and notebookutils.fs.exists(checkpoint):
    previous=json.loads(notebookutils.fs.head(checkpoint,65536))
    if previous.get('status')=='ProviderAccepted':
        outcome=dict(status='AlreadyAcceptedSkipped',sent=False)
    else:
        raise RuntimeError('Prior email outcome needs reconciliation before another send')
elif enabled:
    # Operate one publication run at a time: fs.put is not a distributed lock.
    notebookutils.fs.put(checkpoint,json.dumps(dict(evidence,status='SubmissionStarting')),False)
    try:
        outcome=submit_sender(body,SENDGRID_API_KEY,enabled=True)
    except Exception:
        notebookutils.fs.put(checkpoint,json.dumps(dict(evidence,status='NeedsReconciliation')),True)
        raise
    notebookutils.fs.put(checkpoint,json.dumps(dict(evidence,**outcome)),True)
else:
    outcome=dict(status='NoSendValidated',sent=False)
    notebookutils.fs.put(root+'/config/mail-daily-nosend-'+evidence['deliveryKey']+'.json',
        json.dumps(dict(evidence,**outcome)),True)
SENDGRID_API_KEY=''
del body
notebookutils.notebook.exit(json.dumps(dict(outcome,batchId=BATCH_ID,
    imageCount=evidence['imageCount'],galleryTitle=evidence['galleryTitle'],recipientCount=evidence['recipientCount'],attachmentBytes=len(compact),
    attachmentSha256=evidence['attachmentSha256'])))
'''


def notebook():
    def cell(source, metadata=None):
        return dict(cell_type='code', metadata=metadata or {}, execution_count=None,
                    outputs=[], source=source.splitlines(keepends=True))
    modules = 'import sys,types\n'
    for name in ('snapshot_profiles', 'gallery_filenames', 'gallery_attachment', 'gallery_sendgrid', 'gallery_mail_sender', 'gallery_delivery_email'):
        source = (HERE / (name + '.py')).read_text(encoding='utf-8')
        modules += f'module=types.ModuleType({name!r})\nsys.modules[{name!r}]=module\nexec(compile({source!r},{name+".py"!r},"exec"),module.__dict__)\n'
    return dict(nbformat=4,nbformat_minor=5,metadata=dict(
        kernelspec=dict(display_name='Synapse PySpark',language='python',name='synapse_pyspark'),
        language_info=dict(name='python')),cells=[
        dict(cell_type='markdown',metadata={},source=['# Gallery email from a private recipient JSON\n',
            'No-send by default. Production credential binding requires separate approval.\n']),
        cell(''.join(f'{key} = {value!r}\n' for key,value in PARAMETERS.items()),dict(tags=['parameters'])),
        cell(modules),cell(RUNTIME)])


if __name__ == '__main__':
    (HERE/'NB_Gallery_Delivery_Email.template.ipynb').write_text(json.dumps(notebook(),indent=2)+'\n',encoding='utf-8')
