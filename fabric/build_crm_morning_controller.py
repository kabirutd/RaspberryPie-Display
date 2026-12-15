"""Build the same manual/scheduled controller for explicitly mapped workspaces."""
import json
from pathlib import Path

HERE = Path(__file__).parent
PARAMETERS = dict(RUN_MODE='scheduled', EXECUTE=False, REQUEST_ID='', MAX_WAIT_SECONDS=600,
                  DYNAMICS_REQUIRED=False, VALIDATION_ONLY=False)

RUNTIME = r'''import copy,json,hashlib,re,tempfile,time,requests
from pathlib import Path
from datetime import datetime,timedelta,timezone
from urllib.parse import urlparse,quote
from uuid import UUID
import notebookutils
from crm_morning_controller import Controller,ControllerError,require,boolean

profiles={
 '6b0aa155-8df2-4c63-b7f5-4480e7126d9b':dict(environment='dev',
  lakehouseId='8c4f1204-7d92-4e8c-a705-7283a4be4bb5',exportEnvironment='test',
  # These TV reports use production models; their SAP publication is production.
  # Dev CRM eligibility is separate and must never borrow that production proof.
  sourceWorkspaces=dict(sap='1c4fa557-f851-45a5-9cb1-9265902af95a'),crmSapKey='crm_sap',
  ids=dict(sap='104dbb97-c36d-4a92-ad5d-6d86f30eb582',crm_sap='fca5346e-efa6-4ea8-a608-76ecb4656ddc',silver='eb329485-8a12-4de5-8734-40ec6572d1d5',gold='6227cb82-5c03-480d-9333-41406cbb0f75',tv='3829f3d8-4045-4209-915e-ac7b6383e506',gallery='cfc38a57-2c2e-430d-9b67-6a50f2b5155e')),
 '1c4fa557-f851-45a5-9cb1-9265902af95a':dict(environment='prod',
  lakehouseId='0aa31311-c887-4f14-9a9a-dbc1b2830c16',exportEnvironment='prod',
  ids=dict(sap='104dbb97-c36d-4a92-ad5d-6d86f30eb582',silver='f234bd97-91ff-48cb-a359-3e5c5b856e87',gold='84e4f028-15fa-4d45-a1c0-e1f83454dd5c',tv='5025ce26-eabd-40b2-a168-8d98bd8b38b6',gallery='c089568b-7745-405c-97b3-222c553a7f2d')),
}
context=dict(notebookutils.runtime.context)
workspace=context['currentWorkspaceId']
require(workspace in profiles,'Workspace is not an approved controller environment')
profile=copy.deepcopy(profiles[workspace]);profile['workspaceId']=workspace
profile['ids']['controller']=str(UUID(context['currentNotebookId']))
# Dev TV reports intentionally reuse these existing production semantic models.
profile['modelWorkspaceId']='1c4fa557-f851-45a5-9cb1-9265902af95a'
profile['modelIds']=['bb51a9fe-de56-4500-8493-0bff5034825d','fc9bf957-f35c-4659-b41f-e8824f5c6406']
request_id=str(UUID(REQUEST_ID)) if REQUEST_ID else ''
from uuid import uuid4
request_id=request_id or str(uuid4())
print('CONTROLLER_REQUEST_ID',request_id)
validation_requested=boolean(VALIDATION_ONLY)
require(not validation_requested or RUN_MODE in ('manual','plan'),
 'VALIDATION_ONLY is an explicit manual/plan option, not a scheduled setting')
profile['executionScope']='Validation' if profile['environment']=='dev' or validation_requested else 'Daily'
if profile['executionScope']=='Validation':
 export_files='Files/TV-Display/validation/crm-controller/'+request_id
 profile['tvOverrides']=dict(environment=profile['exportEnvironment'],output_files_path=export_files,pisignage_enabled=False)
 label='Dev' if profile['environment']=='dev' else 'Prod'
 profile['galleryOverrides']=dict(SOURCE_ENVIRONMENT=profile['exportEnvironment'],SOURCE_WORKSPACE_ID=workspace,
  SOURCE_LAKEHOUSE_ID=profile['lakehouseId'],SOURCE_FILES_PATH=export_files,
  CAROUSEL_FOLDER_PATH='Shared Documents/CRMController'+label+'Validation',
  SHAREPOINT_HTML_FILENAME='power-bi-gallery-crm-controller-'+label.lower()+'-latest.html',
  CAROUSEL_CLEANUP_ENABLED=False,CAROUSEL_DELETE_ENABLED=False,SEND_GALLERY_EMAIL=False)
else:export_files='Files/TV-Display'

class FabricAPI:
 def request(self,method,url,body=None,safe=False):
  u=urlparse(url)
  local=u.path.startswith('/v1/workspaces/'+workspace+'/')
  upstream=profile.get('sourceWorkspaces',{}).get('sap',workspace)
  source_root='/v1/workspaces/'+upstream+'/items/'+profile['ids']['sap']+'/jobs/'
  cross_read=(upstream!=workspace and (
   (method=='GET' and u.path.startswith(source_root)) or
   (method=='POST' and safe and bool(re.fullmatch('/v1/workspaces/'+upstream+'/datapipelines/pipelineruns/[0-9a-f-]{36}/queryactivityruns',u.path)))))
  require(local or cross_read,'Unexpected Fabric workspace or cross-workspace mutation')
  target='https://api.fabric.microsoft.com'+u.path+('?' + u.query if u.query else '')
  for attempt in range(3 if safe else 1):
   try:
    r=requests.request(method,target,json=body,
     headers={'Authorization':'Bearer '+notebookutils.credentials.getToken('pbi')},
     timeout=60,allow_redirects=False)
    if not safe or r.status_code not in (429,500,502,503,504) or attempt==2:break
   except (requests.Timeout,requests.ConnectionError):
    if not safe or attempt==2:raise ControllerError('Fabric request outcome needs review') from None
   time.sleep(15*(attempt+1))
  require(200<=r.status_code<300,'Fabric HTTP '+str(r.status_code))
  return r
 def source_workspace(self,key):return profile.get('sourceWorkspaces',{}).get(key,workspace)
 def root(self,key):return 'https://api.fabric.microsoft.com/v1/workspaces/'+self.source_workspace(key)+'/items/'+profile['ids'][key]
 def jobs(self,key):
  rows=[];url=self.root(key)+'/jobs/instances'
  while url:
   p=self.request('GET',url,safe=True).json();rows+=p.get('value',[]);url=p.get('continuationUri')
  return rows
 def schedules(self,key):return self.request('GET',self.root(key)+'/jobs/Pipeline/schedules',safe=True).json().get('value',[])
 def activities(self,key,job):
  stamp=datetime.fromisoformat(job['startTimeUtc'].replace('Z','+00:00'))
  if stamp.tzinfo is None:stamp=stamp.replace(tzinfo=timezone.utc)
  now=datetime.now(timezone.utc)
  body=dict(filters=[],orderBy=[],lastUpdatedAfter=stamp.isoformat(),lastUpdatedBefore=(now+timedelta(hours=1)).isoformat())
  url='https://api.fabric.microsoft.com/v1/workspaces/'+self.source_workspace(key)+'/datapipelines/pipelineruns/'+job['id']+'/queryactivityruns'
  result=self.request('POST',url,body,safe=True).json()
  return result.get('value',[]) if isinstance(result,dict) else result
 def submit(self,key,parameters):
  require(key in ('gold','tv','gallery'),'Child target denied')
  r=self.request('POST',self.root(key)+'/jobs/instances?jobType=Pipeline',dict(executionData=dict(parameters=parameters)))
  require(r.status_code==202,'Pipeline submission was not accepted')
  p=urlparse(r.headers.get('Location',''))
  prefix='/v1/workspaces/'+workspace+'/items/'+profile['ids'][key]+'/jobs/instances/'
  require(p.path.startswith(prefix),'Wrong accepted job location')
  return str(UUID(p.path[len(prefix):]))
 def job(self,key,job_id):return self.request('GET',self.root(key)+'/jobs/instances/'+str(UUID(job_id)),safe=True).json()

class OneLakeJournal:
 def __init__(self):
  self.item=f'abfss://{workspace}@onelake.dfs.fabric.microsoft.com/{profile["lakehouseId"]}/'
  self.root=self.item+'Files/TV-Display/controller-'+profile['environment']
 def read(self,path):
  with tempfile.TemporaryDirectory() as folder:
   f=Path(folder)/'record.json';require(notebookutils.fs.cp(path,f.as_uri(),False) is not False,'OneLake read failed')
   return json.loads(f.read_text(encoding='utf-8-sig'))
 def optional(self,rid):
  path=self.root+'/runs/'+str(UUID(rid))+'.json'
  return self.read(path) if notebookutils.fs.exists(path) else None
 def save(self,receipt):
  path=self.root+'/runs/'+str(UUID(receipt['requestId']))+'.json'
  notebookutils.fs.mkdirs(path.rsplit('/',1)[0])
  require(notebookutils.fs.put(path,json.dumps(receipt),True) is not False,'Controller receipt write failed')
 def acquire(self,rid):
  notebookutils.fs.mkdirs(self.root+'/locks')
  url='https://onelake.dfs.fabric.microsoft.com/'+workspace+'/'+profile['lakehouseId']+'/Files/TV-Display/controller-'+profile['environment']+'/locks/morning.lock'
  h={'Authorization':'Bearer '+notebookutils.credentials.getToken('storage'),'x-ms-version':'2021-06-08','If-None-Match':'*'}
  r=requests.put(url,params={'resource':'file'},headers=h,timeout=60,allow_redirects=False)
  require(r.status_code==201 and 'if-none-match' not in r.headers.get('x-ms-rejected-headers','').lower() and bool(r.headers.get('ETag')),
   'Controller lock unavailable; inspect the prior owner and child jobs, not an automatic takeover')
  lock=dict(url=url,etag=r.headers['ETag'])
  notebookutils.fs.put(self.root+'/locks/last-owner.json',json.dumps(dict(requestId=rid,startedUtc=datetime.now(timezone.utc).isoformat())),True)
  return lock
 def release(self,lock):
  r=requests.delete(lock['url'],headers={'Authorization':'Bearer '+notebookutils.credentials.getToken('storage'),
    'x-ms-version':'2021-06-08','If-Match':lock['etag']},timeout=60,allow_redirects=False)
  require(r.status_code in (200,202),'Controller completed, but lock release needs reconciliation')
 def export_for(self,tv_run_id,receipt):
  root=self.item+export_files.rstrip('/')
  pointer=self.read(root+'/latest.json');batch=pointer.get('runId','')
  require(bool(re.fullmatch(r'[A-Za-z0-9_-]{1,100}',batch)),'Invalid export batch reference')
  require(pointer.get('manifestPath')==f'runs/{batch}/manifest.json' and pointer.get('successPath')==f'runs/{batch}/_SUCCESS.json','Invalid export pointer paths')
  return self.read(root+'/'+pointer['manifestPath']),self.read(root+'/'+pointer['successPath'])

runner=Controller(FabricAPI(),OneLakeJournal(),profile,clock=lambda:datetime.now(timezone.utc),
 sleep=time.sleep,monotonic=time.monotonic,context=context)
result=runner.run(run_mode=RUN_MODE,execute=EXECUTE,request_id=request_id,wait_seconds=int(MAX_WAIT_SECONDS),
 dynamics_required=DYNAMICS_REQUIRED)
print(json.dumps(result))
notebookutils.notebook.exit(json.dumps(result))
'''


def notebook():
    def cell(text, metadata=None):
        return dict(cell_type='code', metadata=metadata or {}, execution_count=None,
                    outputs=[], source=text.splitlines(keepends=True))
    module = (HERE / 'crm_morning_controller.py').read_text(encoding='utf-8')
    bundle = ('import sys,types\nmodule=types.ModuleType("crm_morning_controller")\n'
              'sys.modules["crm_morning_controller"]=module\n'
              f'exec(compile({module!r},"crm_morning_controller.py","exec"),module.__dict__)\n')
    return dict(nbformat=4, nbformat_minor=5, metadata=dict(
        kernel_info=dict(name='jupyter', jupyter_kernel_name='python3.12'),
        kernelspec=dict(display_name='Jupyter', name='jupyter'),
        language_info=dict(name='python')), cells=[
            dict(cell_type='markdown', metadata={}, source=['# CRM morning controller\n',
                 'Interactive defaults preview only. Manual execution needs RUN_MODE="manual" and EXECUTE=True.\n']),
            cell(''.join(f'{k} = {v!r}\n' for k,v in PARAMETERS.items()), dict(tags=['parameters'])),
            cell(bundle), cell(RUNTIME)])


def manual_pipeline(workspace_id, notebook_id):
    """One manual Run dialog; safe preview by default, no schedule is created."""
    from uuid import UUID
    if workspace_id not in ('6b0aa155-8df2-4c63-b7f5-4480e7126d9b',
                            '1c4fa557-f851-45a5-9cb1-9265902af95a'):
        raise ValueError('Explicit approved workspace mapping required')
    notebook_id = str(UUID(notebook_id))
    def expression(name):
        return dict(type='Expression', value='@pipeline().parameters.' + name)
    return dict(properties=dict(concurrency=1, parameters=dict(
        EXECUTE=dict(type='Bool', defaultValue=False),
        REQUEST_ID=dict(type='String', defaultValue=''),
        MAX_WAIT_SECONDS=dict(type='Int', defaultValue=600),
        DYNAMICS_REQUIRED=dict(type='Bool', defaultValue=False),
        VALIDATION_ONLY=dict(type='Bool', defaultValue=False)), activities=[dict(
            name='Run_Manual_Readiness_Controller', type='TridentNotebook', dependsOn=[],
            policy=dict(timeout='08:00:00', retry=0, retryIntervalInSeconds=30,
                        secureInput=False, secureOutput=False),
            typeProperties=dict(workspaceId=workspace_id, notebookId=notebook_id, parameters=dict(
                RUN_MODE=dict(type='string', value='manual'),
                EXECUTE=dict(type='bool', value=expression('EXECUTE')),
                REQUEST_ID=dict(type='string', value=expression('REQUEST_ID')),
                DYNAMICS_REQUIRED=dict(type='bool', value=expression('DYNAMICS_REQUIRED')),
                VALIDATION_ONLY=dict(type='bool', value=expression('VALIDATION_ONLY')),
                MAX_WAIT_SECONDS=dict(type='int', value=expression('MAX_WAIT_SECONDS')))))]))


if __name__ == '__main__':
    (HERE / 'NB_CRM_Morning_Readiness.template.ipynb').write_text(
        json.dumps(notebook(), indent=2) + '\n', encoding='utf-8')
