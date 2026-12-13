"""Generate a dev-only sender notebook. Publishing and credentials are separate."""
import json
from pathlib import Path

HERE = Path(__file__).parent
RUNTIME = r'''import hashlib,json,re,tempfile,uuid
from pathlib import Path
import notebookutils
from gallery_mail_sender import prepare_sender, submit_sender

approved_recipient = 'mohammad.kabir@vinsonprocess.com'
approved_workspace = '6b0aa155-8df2-4c63-b7f5-4480e7126d9b'
approved_lakehouse = '8c4f1204-7d92-4e8c-a705-7283a4be4bb5'
if WORKSPACE_ID != approved_workspace or LAKEHOUSE_ID != approved_lakehouse:
    raise ValueError('Sender is restricted to approved dev gallery storage')
if type(SEND_ENABLED) is not bool:
    raise ValueError('SEND_ENABLED must be a Boolean')
if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', BATCH_ID) or not re.fullmatch(r'[a-f0-9]{64}', HTML_SHA256):
    raise ValueError('Invalid exact gallery reference')
root = f'abfss://{WORKSPACE_ID}@onelake.dfs.fabric.microsoft.com/{LAKEHOUSE_ID}/Files/TV-Display/gallery-automation-dev'
path = root+'/'+BATCH_ID+'/'+HTML_SHA256+'/index.html'
with tempfile.TemporaryDirectory() as folder:
    local = Path(folder)/'gallery.html'
    if notebookutils.fs.cp(path,local.as_uri(),False) is False:
        raise RuntimeError('Gallery read failed')
    payload = local.read_bytes()
config=json.loads(notebookutils.fs.head(root+'/config/email.dev.json',65536))
metadata=dict(batchId=BATCH_ID,htmlSha256=HTML_SHA256,imageCount=6,
              filename='power-bi-gallery-'+BATCH_ID+'.html')
compact,body,evidence=prepare_sender(payload,metadata,config,approved_recipient=approved_recipient)
compact_path=root+'/'+BATCH_ID+'/'+evidence['attachmentSha256']+'/index.html'
notebookutils.fs.put(compact_path,compact.decode('utf-8'),True)
checkpoint=root+'/config/mail-attempt-'+evidence['deliveryKey']+'.json'
if SEND_ENABLED:
    if notebookutils.fs.exists(checkpoint):
        raise RuntimeError('An email attempt already exists; reconcile before another send')
    # Manual dev test only: fs.put is not claimed as a distributed atomic lock.
    notebookutils.fs.put(checkpoint,json.dumps(dict(evidence,status='SubmissionStarting')),False)
    try:
        outcome=submit_sender(body,SENDGRID_API_KEY,enabled=True)
    except Exception:
        notebookutils.fs.put(checkpoint,json.dumps(dict(evidence,status='NeedsReconciliation')),True)
        raise
    notebookutils.fs.put(checkpoint,json.dumps(dict(evidence,**outcome)),True)
else:
    outcome=submit_sender(body,'',enabled=False)
    notebookutils.fs.put(root+'/config/mail-nosend-'+evidence['deliveryKey']+'.json',
        json.dumps(dict(evidence,**outcome)),True)
SENDGRID_API_KEY=''
del body
notebookutils.notebook.exit(json.dumps(dict(outcome,batchId=BATCH_ID,imageCount=6,
    attachmentBytes=len(compact),attachmentSha256=evidence['attachmentSha256'])))
'''


def notebook():
    def cell(source, metadata=None):
        return dict(cell_type='code',metadata=metadata or {},execution_count=None,
                    outputs=[],source=source.splitlines(keepends=True))
    parameters="WORKSPACE_ID = ''\nLAKEHOUSE_ID = ''\nBATCH_ID = ''\nHTML_SHA256 = ''\nSEND_ENABLED = False\nSENDGRID_API_KEY = ''\n"
    modules='import sys,types\n'
    for name in ['gallery_attachment','gallery_sendgrid','gallery_mail_sender']:
        source=(HERE/(name+'.py')).read_text(encoding='utf-8')
        modules+=f'module=types.ModuleType({name!r})\nsys.modules[{name!r}]=module\nexec(compile({source!r},{name+".py"!r},"exec"),module.__dict__)\n'
    return dict(nbformat=4,nbformat_minor=5,metadata=dict(
        kernelspec=dict(display_name='Synapse PySpark',language='python',name='synapse_pyspark'),
        language_info=dict(name='python')),cells=[
        dict(cell_type='markdown',metadata={},source=['# Isolated dev gallery mail sender\n',
            'Reads exact OneLake bytes; defaults to no-send. No TV pipeline references.\n']),
        cell(parameters,{'tags':['parameters']}),cell(modules),cell(RUNTIME)])


if __name__ == '__main__':
    (HERE/'NB_Gallery_Email_Dev.ipynb').write_text(json.dumps(notebook(),indent=2)+'\n',encoding='utf-8')
