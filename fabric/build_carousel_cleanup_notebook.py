"""Build the isolated ownership/backup verifier. Native pipeline removes files."""
import json
from pathlib import Path

HERE = Path(__file__).parent
PARAMETERS = dict(ENVIRONMENT='dev', WORKSPACE_ID='', LAKEHOUSE_ID='', MODE='plan',
    RUN_ID='', CAROUSEL_FOLDER_PATH='', PUBLICATION_JSON='{}', INVENTORY_JSON='[]',
    PUBLICATION_CONFIRMED=False, DELETE_ENABLED=False, CLEANUP_ENABLED=False)
RUNTIME = r'''import hashlib,json,re,tempfile
from pathlib import Path
from datetime import datetime,timezone
import notebookutils
from gallery_carousel_cleanup import digest,folder,target_policy,empty_ledger,plan_cleanup,verify_backups,commit_cleanup

storage={'dev':('6b0aa155-8df2-4c63-b7f5-4480e7126d9b','8c4f1204-7d92-4e8c-a705-7283a4be4bb5'),
         'prod':('1c4fa557-f851-45a5-9cb1-9265902af95a','0aa31311-c887-4f14-9a9a-dbc1b2830c16')}
if ENVIRONMENT not in storage or (WORKSPACE_ID,LAKEHOUSE_ID)!=storage[ENVIRONMENT]:raise ValueError('Cleanup storage mapping mismatch')
if PUBLICATION_CONFIRMED is not True or type(DELETE_ENABLED) is not bool or type(CLEANUP_ENABLED) is not bool:raise ValueError('Cleanup requires successful publication and Boolean controls')
if CLEANUP_ENABLED is False:
    notebookutils.notebook.exit(json.dumps(dict(status='CleanupDisabled',candidates=[],deleteCandidates=[],backupFolder='',candidateCount=0)))
if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}',RUN_ID):raise ValueError('Invalid cleanup run reference')
folder(CAROUSEL_FOLDER_PATH)
root=f'abfss://{WORKSPACE_ID}@onelake.dfs.fabric.microsoft.com/{LAKEHOUSE_ID}/Files/TV-Display/gallery-automation-{ENVIRONMENT}'
def read_json(path):
    with tempfile.TemporaryDirectory() as f:
        p=Path(f)/'record.json'
        if notebookutils.fs.cp(path,p.as_uri(),False) is False:raise RuntimeError('Cleanup record read failed')
        return json.loads(p.read_text(encoding='utf-8-sig'))
def write(path,value,overwrite=False):
    if notebookutils.fs.put(path,json.dumps(value),overwrite) is False:raise RuntimeError('Cleanup record write failed')
policy=read_json(root+'/config/carousel-cleanup.'+ENVIRONMENT+'.json')
target=target_policy(policy,CAROUSEL_FOLDER_PATH)
key=hashlib.sha256(CAROUSEL_FOLDER_PATH.lower().encode()).hexdigest()[:24]
ledger_path=root+'/carousel-cleanup/targets/'+key+'/ledger.json'
ledger=read_json(ledger_path) if notebookutils.fs.exists(ledger_path) else empty_ledger(CAROUSEL_FOLDER_PATH,target['consumerId'])
context=root+'/carousel-cleanup/receipts/'+RUN_ID
notebookutils.fs.mkdirs(context)
backup_relative=f'TV-Display/gallery-automation-{ENVIRONMENT}/carousel-cleanup/backups/'+RUN_ID+'/images'
backup_root=root+'/carousel-cleanup/backups/'+RUN_ID+'/images'
now=datetime.now(timezone.utc).isoformat()
if MODE=='plan':
    publication=json.loads(PUBLICATION_JSON)
    inventory=json.loads(INVENTORY_JSON)
    planned=plan_cleanup(publication,inventory,ledger,policy,folder_path=CAROUSEL_FOLDER_PATH)
    planned['runId']=RUN_ID;planned['createdUtc']=now
    if notebookutils.fs.exists(context+'/plan.json'):
        existing=read_json(context+'/plan.json')
        for field in ('batchId','htmlSha256','folderPath','ledgerHash','policyHash'):
            if existing[field]!=planned[field]:raise ValueError('Cleanup run reference already belongs to another publication')
        planned=existing
    else:write(context+'/plan.json',planned)
    notebookutils.fs.mkdirs(backup_root)
    result=dict(status='CleanupPlanned',candidates=planned['candidates'],backupFolder=backup_relative,
                candidateCount=len(planned['candidates']),protectedCount=len(planned['held']))
elif MODE=='verify':
    planned=read_json(context+'/plan.json');observed={}
    for image in planned['candidates']:
        with tempfile.TemporaryDirectory() as f:
            p=Path(f)/'backup.png'
            if notebookutils.fs.cp(backup_root+'/'+image['name'],p.as_uri(),False) is False:raise RuntimeError('Retired PNG backup read failed')
            payload=p.read_bytes()
        observed[image['name'].lower()]=dict(sha256=hashlib.sha256(payload).hexdigest(),bytes=len(payload))
    checked=verify_backups(planned,observed,ledger,policy,delete_enabled=DELETE_ENABLED)
    write(context+'/verified.json',checked,True)
    result=dict(status='BackupsVerified',deleteCandidates=checked['deleteCandidates'],
                verifiedCount=len(checked['verified']),changedCount=len(checked['changed']))
elif MODE=='commit':
    planned=read_json(context+'/plan.json');checked=read_json(context+'/verified.json')
    if checked['deleteEnabled'] is not DELETE_ENABLED:raise ValueError('Cleanup controls changed after verification')
    updated,result=commit_cleanup(planned,checked,ledger,policy,json.loads(INVENTORY_JSON),run_id=RUN_ID,now=now)
    if DELETE_ENABLED:
        notebookutils.fs.mkdirs(root+'/carousel-cleanup/targets/'+key)
        write(ledger_path,updated,True)
    write(context+'/completed.json',dict(result,completedUtc=now,backupRetentionDays=planned['backupRetentionDays'],
        backupFolder=backup_relative,backupAutoPurgeEnabled=False,folderPath=CAROUSEL_FOLDER_PATH),True)
else:raise ValueError('Unsupported cleanup phase')
notebookutils.notebook.exit(json.dumps(result))
'''


def notebook():
    def code(text,metadata=None):
        return dict(cell_type='code',metadata=metadata or {},execution_count=None,outputs=[],source=text.splitlines(True))
    source=(HERE/'gallery_carousel_cleanup.py').read_text(encoding='utf-8')
    bundle='import sys,types\nmodule=types.ModuleType("gallery_carousel_cleanup")\nsys.modules["gallery_carousel_cleanup"]=module\n'+f'exec(compile({source!r},"gallery_carousel_cleanup.py","exec"),module.__dict__)\n'
    return dict(nbformat=4,nbformat_minor=5,metadata=dict(kernelspec=dict(display_name='Synapse PySpark',language='python',name='synapse_pyspark'),language_info=dict(name='python')),cells=[
        dict(cell_type='markdown',metadata={},source=['# Owned carousel image cleanup\n','Private ownership registry and verified recovery copies; deletion defaults off.\n']),
        code(''.join(f'{k} = {v!r}\n' for k,v in PARAMETERS.items()),dict(tags=['parameters'])),code(bundle),code(RUNTIME)])


if __name__=='__main__':
    (HERE/'NB_Gallery_Carousel_Cleanup.template.ipynb').write_text(json.dumps(notebook(),indent=2)+'\n',encoding='utf-8')
