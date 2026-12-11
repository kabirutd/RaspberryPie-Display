"""Controlled report-only TV promotion. Run from a separate Fabric setup notebook.

No Warehouse or semantic-model mutations are implemented. New items are tracked
before later steps; an ambiguous create is never blindly retried. API delivery
is staged disabled, without copying credentials or changing piSignage.
"""
from __future__ import annotations

import ast
import base64
import copy
import hashlib
import json
import re
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                    ensure_ascii=False).encode()).hexdigest()


def report_fingerprint(definition):
    parts = {}
    references=' '.join(base64.b64decode(p['payload']).decode('utf-8') for p in definition['parts']
        if p['path'].startswith('definition/') and p['path'].endswith('.json'))
    for part in definition['parts']:
        path = part['path']
        if path in {'.platform', 'definition.pbir','semanticModelDiagramLayout.json'} or path.startswith('.pbi/'):
            continue
        if path.startswith('StaticResources/SharedResources/BaseThemes/') and Path(path).stem not in references:
            continue
        raw = base64.b64decode(part['payload'])
        if path.endswith('.json'):
            raw = json.dumps(json.loads(raw),sort_keys=True,separators=(',', ':'),ensure_ascii=False).encode()
        parts[path] = hashlib.sha256(raw).hexdigest()
    groups = {}
    for path, sha in parts.items():
        segments = path.split('/')
        group = '/'.join(segments[:3]) if path.startswith('definition/pages/') and len(segments)>3 else path
        if path.startswith(('StaticResources/','CustomVisuals/')):
            group = segments[0]
        groups.setdefault(group,{})[path] = sha
    return {'sha256':digest(parts),'partCount':len(parts),
            'groups':{key:digest(value) for key,value in groups.items()}}


def notebook_parameters(notebook):
    cell = next(c for c in notebook['cells'] if 'parameters' in c.get('metadata',{}).get('tags',[]))
    result = {}
    for node in ast.parse(''.join(cell['source'])).body:
        if isinstance(node,ast.Assign) and len(node.targets)==1 and isinstance(node.targets[0],ast.Name):
            result[node.targets[0].id] = ast.literal_eval(node.value)
    return result


def set_notebook_parameters(notebook, values):
    result = copy.deepcopy(notebook)
    cell = next(c for c in result['cells'] if 'parameters' in c.get('metadata',{}).get('tags',[]))
    parameters = notebook_parameters(result)
    parameters.update(values)
    cell['source'] = [f'{key} = {value!r}\n' for key,value in parameters.items()]
    # Absolute OneLake paths are used. Never retain a dev lakehouse/session binding.
    result['metadata'].pop('dependencies',None)
    for cell in result['cells']:
        if cell['cell_type']=='code':
            cell.update(outputs=[],execution_count=None)
            compile(''.join(cell['source']),'<promoted-notebook>','exec')
    return result


def promote_config(source, target_workspace, report_map, extra_watermarks=None):
    config = copy.deepcopy(source)
    config['environment'] = 'prod'
    config.setdefault('settings',{}).update(timeZone='America/Chicago')
    for row in config['images']:
        row['reportId'] = report_map[row['reportId']]
        row['workspaceId'] = target_workspace
        row.pop('reportUrl',None)
    for rule in config['freshnessChecks']:
        original = rule['reportId']
        rule['reportId'] = report_map[original]
        rule['reportWorkspaceId'] = target_workspace
        if original in (extra_watermarks or {}):
            primary = {k:rule[k] for k in ['query','column','sourceTimeZone','valueKind'] if k in rule}
            primary['name'] = 'delivery-fact-load'
            rule['watermarks'] = [primary]+copy.deepcopy(extra_watermarks[original])
            for key in ['query','column','sourceTimeZone','valueKind']:
                rule.pop(key,None)
    for rule in config.get('freshnessExemptReports',[]):
        rule['reportId']=report_map[rule['reportId']]
        rule['reportWorkspaceId']=target_workspace
    covered = {(r['reportWorkspaceId'],r['reportId']) for r in config['freshnessChecks']+config.get('freshnessExemptReports',[])}
    if any((r['workspaceId'],r['reportId']) not in covered for r in config['images']):
        raise ValueError('Promoted images lack freshness rules')
    return config


class FabricAPI:
    def __init__(self, utils, session=None):
        import requests
        self.utils = utils
        self.session = session or requests.Session()

    def request(self, method, url, body=None):
        parsed = urlsplit(url)
        if parsed.scheme!='https' or parsed.hostname not in {
                'api.fabric.microsoft.com','api.powerbi.com',
                'wabi-west-us-e-primary-redirect.analysis.windows.net'}:
            raise ValueError('Unexpected API endpoint')
        if method!='GET' and any(segment in parsed.path for segment in ['/warehouses/','/semanticModels/','/datasets/']):
            if not parsed.path.endswith(('/getDefinition','/executeQueries')):
                raise ValueError('Warehouse/model mutation prohibited in this promotion')
        response = self.session.request(method,url,json=body,timeout=120,allow_redirects=False,
            headers={'Authorization':'Bearer '+self.utils.credentials.getToken('pbi')})
        if not 200<=response.status_code<300:
            try: code=response.json().get('errorCode','')
            except ValueError: code=''
            raise RuntimeError(f'{method} API failed: HTTP {response.status_code} {code}')
        return response

    def operation(self, method, url, body=None, result=True):
        response = self.request(method,url,body)
        if response.status_code!=202:
            return response.json() if response.content else {}
        location = response.headers['Location']
        for _ in range(120):
            state = self.request('GET',location).json()
            if state['status']=='Succeeded':
                return self.request('GET',location+'/result').json() if result else state
            if state['status'] in {'Failed','Cancelled'}:
                raise RuntimeError('Fabric operation failed; inspect private operation history')
            time.sleep(2)
        raise RuntimeError('Fabric operation timed out; reconcile before repeating')

    def inventory(self, workspace):
        result, url = [], f'https://api.fabric.microsoft.com/v1/workspaces/{workspace}/items'
        while url:
            body = self.request('GET',url).json()
            result.extend(body.get('value',[]))
            url = body.get('continuationUri')
        return result

    def definition(self, workspace, kind, item, format=None):
        url = f'https://api.fabric.microsoft.com/v1/workspaces/{workspace}/{kind}/{item}/getDefinition'
        if format: url+='?format='+format
        return self.operation('POST',url)['definition']


class ProductionMigration:
    def __init__(self, settings, source_commit, utils=None):
        if not re.fullmatch('[a-f0-9]{40}',source_commit):
            raise ValueError('Pin the reviewed integration source commit')
        if settings['sourceWorkspace']==settings['targetWorkspace']:
            raise ValueError('Dev and production workspaces must differ')
        if utils is None:
            import notebookutils
            utils=notebookutils
        self.utils, self.settings, self.commit = utils, settings, source_commit
        self.api = FabricAPI(utils)
        self.dev, self.prod = settings['sourceWorkspace'],settings['targetWorkspace']
        self.base = f'https://api.fabric.microsoft.com/v1/workspaces/{self.prod}'
        self.devroot = (f"abfss://{self.dev}@onelake.dfs.fabric.microsoft.com/"
                        f"{settings['sourceLakehouse']}/Files/TV-Display")
        self.control = self.devroot+'/config/production-migration/record.json'
        self.record = self.read(self.control) if utils.fs.exists(self.control) else {
            'schemaVersion':1,'sourceWorkspace':self.dev,'targetWorkspace':self.prod,
            'sourceCommit':source_commit,'phase':'New','reports':{},'createdItems':[],
            'createdAtUtc':datetime.now(timezone.utc).isoformat(),'deliveryEnabled':False}
        if self.record['sourceWorkspace']!=self.dev or self.record['targetWorkspace']!=self.prod:
            raise ValueError('Migration journal belongs to another destination')
        if self.record.get('pending'):
            raise RuntimeError('An incomplete mutation exists; reconcile the private journal before repeating')
        self.root = self.record.get('productionRoot')

    def read(self,path):
        # fs.head can truncate service responses even when a larger limit is supplied.
        with tempfile.TemporaryDirectory() as directory:
            target=Path(directory)/'record.json'
            if self.utils.fs.cp(path,target.as_uri(),False) is False:
                raise RuntimeError('Could not read migration evidence')
            if target.stat().st_size>64*1024*1024:
                raise RuntimeError('Migration evidence exceeds 64 MiB')
            return json.loads(target.read_text(encoding='utf-8-sig'))

    def write(self,path,value):
        self.utils.fs.mkdirs(path.rsplit('/',1)[0])
        if self.utils.fs.put(path,json.dumps(value,indent=2),True) is False:
            raise RuntimeError('Could not persist migration evidence')

    def save(self):
        self.write(self.control,self.record)
        if self.root:
            self.write(self.root+'/config/deployment.prod.json',self.record)

    def source(self,name):
        import requests
        response=requests.get(f'https://raw.githubusercontent.com/kabirutd/RaspberryPie-Display/{self.commit}/fabric/{name}',timeout=90)
        response.raise_for_status()
        return response.text

    def capture(self):
        """Read live definitions and compare reviewed source before production writes."""
        inventory = self.api.inventory(self.prod)
        self.record['beforeInventory'] = inventory
        self.record['sourceScheduleBefore'] = self.api.request('GET',
            f"https://api.fabric.microsoft.com/v1/workspaces/{self.dev}/items/{self.settings['sourcePipeline']}/jobs/Pipeline/schedules").json()
        comparisons = {}
        for candidate in self.settings['reports']:
            report_id = candidate['sourceReportId']
            metadata = self.api.request('GET',f'https://api.powerbi.com/v1.0/myorg/groups/{self.dev}/reports/{report_id}').json()
            if metadata['datasetId']!=candidate['modelId'] or metadata.get('datasetWorkspaceId',self.prod)!=self.prod:
                raise RuntimeError('Source report is not bound to the expected production model')
            definition = self.api.definition(self.dev,'reports',report_id)
            actual=report_fingerprint(definition)
            expected=candidate['expectedFingerprint']
            comparisons[candidate['key']]={'matches':actual==expected,'actual':actual,'expected':expected}
            self.write(self.devroot+'/config/production-migration/source-'+candidate['key']+'.json',definition)
            self.record['reports'].setdefault(candidate['key'],{}).update(sourceReportId=report_id,
                modelId=candidate['modelId'],sourceCommit=candidate['sourceCommit'],sourceFingerprint=actual)
        self.record['sourceComparisons'] = comparisons
        self.record['modelFingerprintsBefore'] = {c['modelId']:digest(self.api.definition(self.prod,'semanticModels',c['modelId'])) for c in self.settings['reports']}
        self.record['phase']='Captured'
        self.save()
        print(json.dumps({'phase':'Captured','matches':{k:v['matches'] for k,v in comparisons.items()},
                          'targetTvItems':[i for i in inventory if 'TV' in i['displayName']]}))
        return comparisons

    def create_item(self,kind,name,key,body):
        if self.record.get(key): return self.record[key]
        if any(i['displayName']==name for i in self.api.inventory(self.prod)):
            raise RuntimeError('Untracked production name collision: '+name)
        self.record['pending']={'kind':kind,'name':name,'key':key}
        self.save()
        item=self.api.operation('POST',self.base+'/'+kind,{'displayName':name,**body})
        self.record[key]=item['id']
        self.record['createdItems'].append({'id':item['id'],'name':name,'kind':kind})
        self.record.pop('pending')
        self.save()
        return item['id']

    def promote_reports(self):
        if not self.record.get('sourceComparisons') or not all(v['matches'] for v in self.record['sourceComparisons'].values()):
            raise RuntimeError('Live dev reports differ from the reviewed source; promotion held')
        for candidate in self.settings['reports']:
            entry=self.record['reports'][candidate['key']]
            if entry.get('productionReportId'): continue
            if any(i['displayName']==candidate['targetName'] for i in self.api.inventory(self.prod)):
                raise RuntimeError('Untracked production report name collision')
            self.record['pending']={'kind':'ReportClone','name':candidate['targetName']}
            self.save()
            response=self.api.request('POST',f"https://api.powerbi.com/v1.0/myorg/groups/{self.dev}/reports/{candidate['sourceReportId']}/Clone",
                {'name':candidate['targetName'],'targetWorkspaceId':self.prod,'targetModelId':candidate['modelId']})
            report=response.json()
            entry.update(productionReportId=report['id'],productionName=candidate['targetName'])
            self.record['createdItems'].append({'id':report['id'],'name':candidate['targetName'],'kind':'reports'})
            self.record.pop('pending')
            self.save()
            self.verify_report(candidate)
        self.record['phase']='ReportsPromoted'
        self.save()
        print(json.dumps({'phase':self.record['phase'],'reports':self.record['reports']}))

    def verify_report(self,candidate):
        entry=self.record['reports'][candidate['key']]
        report=self.api.request('GET',f"https://api.powerbi.com/v1.0/myorg/groups/{self.prod}/reports/{entry['productionReportId']}").json()
        if report['datasetId']!=candidate['modelId'] or report.get('datasetWorkspaceId',self.prod)!=self.prod:
            raise RuntimeError('Promoted report model binding differs')
        definition=self.api.definition(self.prod,'reports',report['id'])
        if report_fingerprint(definition)!=entry['sourceFingerprint']:
            raise RuntimeError('Promoted report content differs from source')
        pages=self.api.request('GET',f"https://api.powerbi.com/v1.0/myorg/groups/{self.prod}/reports/{report['id']}/pages").json()['value']
        entry.update(bindingVerified=True,contentVerified=True,pages=pages)
        self.write(self.devroot+'/config/production-migration/production-'+candidate['key']+'.json',definition)
        self.save()

    def stage_export(self,extra_watermarks=None):
        if len(self.record['reports'])!=len(self.settings['reports']) or not all(r.get('contentVerified') for r in self.record['reports'].values()):
            raise RuntimeError('Report verification is incomplete')
        lakehouse=self.create_item('lakehouses','LH_TV_Display','lakehouseId',
            {'description':'Production TV PNG batches and configuration; no warehouse tables.'})
        self.root=f'abfss://{self.prod}@onelake.dfs.fabric.microsoft.com/{lakehouse}/Files/TV-Display'
        self.record['productionRoot']=self.root
        self.save()
        source_config=self.read(self.devroot+'/config/reports.test.json')
        report_map={r['sourceReportId']:r['productionReportId'] for r in self.record['reports'].values()}
        config=promote_config(source_config,self.prod,report_map,extra_watermarks)
        for row in config['images']:
            entry=next(r for r in self.record['reports'].values() if r['productionReportId']==row['reportId'])
            if row['pageId'] not in {p['name'] for p in entry['pages']}:
                raise RuntimeError('Configured page missing in production')
        self.write(self.root+'/config/reports.prod.json',config)
        notebook=json.loads(self.source('NB_TV_Display_Export_Pilot.ipynb'))
        params={'environment':'prod','mode':'validate','config_workspace_id':self.prod,
            'config_lakehouse_id':lakehouse,'config_files_path':'Files/TV-Display/config/reports.prod.json',
            'output_workspace_id':self.prod,'output_lakehouse_id':lakehouse,'output_files_path':'Files/TV-Display',
            'source_workspace_override':'','report_overrides_json':'{}','auth_mode':'notebook',
            'freshness_required':'true','freshness_timezone':'America/Chicago',
            'freshness_wait_seconds':'600','freshness_poll_seconds':'30',
            'freshness_retry_enabled':'true','freshness_retry_cutoff':'09:00','freshness_retry_delay_seconds':'900'}
        notebook=set_notebook_parameters(notebook,params)
        notebook_id=self.create_item('notebooks','NB_TV_Display_Export_Parameterized','notebookId',
            {'description':'Production report PNG export; Central freshness and bounded morning retries.',
             'definition':{'format':'ipynb','parts':[{'path':'notebook-content.ipynb','payloadType':'InlineBase64',
                'payload':base64.b64encode(json.dumps(notebook).encode()).decode()}]}})
        pipeline=json.loads(self.source('pipeline-content.template.json'))
        for key,value in notebook_parameters(notebook).items():
            pipeline['properties']['parameters'][key]['defaultValue']=value
        pipeline['properties']['parameters']['mode']['defaultValue']='export'
        pipeline['properties']['activities'][0]['typeProperties'].update(notebookId=notebook_id,workspaceId=self.prod)
        pipeline_id=self.create_item('dataPipelines','PL_TV_Display_Export_Parameterized','pipelineId',
            {'description':'Daily production TV export at 07:00 Central; delivery held separately.',
             'definition':{'parts':[{'path':'pipeline-content.json','payloadType':'InlineBase64',
                'payload':base64.b64encode(json.dumps(pipeline).encode()).decode()}]}})
        self.record.update(phase='ExportStaged',parameters=params,configHash=digest(config),imageCount=len(config['images']))
        self.save()
        print(json.dumps({'phase':self.record['phase'],'lakehouseId':lakehouse,'notebookId':notebook_id,
                          'pipelineId':pipeline_id,'imageCount':len(config['images']),'scheduleEnabled':False}))

    def stage_disabled_delivery(self):
        definition=self.api.definition(self.dev,'notebooks',self.settings['sourceDeliveryNotebook'],'ipynb')
        nb=json.loads(base64.b64decode(next(p for p in definition['parts'] if p['path'].endswith('.ipynb'))['payload']))
        nb=set_notebook_parameters(nb,{'delivery_mode':'disabled','delivery_environment':'prod',
            'source_workspace_id':self.prod,'source_lakehouse_id':self.record['lakehouseId'],
            'source_files_path':'Files/TV-Display','source_batch_id':'',
            'delivery_config_path':'Files/TV-Display/config/pisignage.prod.json',
            'delivery_config_json':'','credential_connection_id':''})
        self.create_item('notebooks','NB_TV_Display_PiSignage_Delivery','deliveryNotebookId',
            {'description':'Production delivery staged DISABLED; unattended API authentication unresolved.',
             'definition':{'format':'ipynb','parts':[{'path':'notebook-content.ipynb','payloadType':'InlineBase64',
                'payload':base64.b64encode(json.dumps(nb).encode()).decode()}]}})
        self.record['deliveryState']='Disabled: no connection binding, no schedule, no piSignage calls'
        self.save()
        print(json.dumps({'deliveryNotebookId':self.record['deliveryNotebookId'],'state':self.record['deliveryState']}))

    def run_export_test(self):
        if self.record.get('testJobLocation'):
            raise RuntimeError('Test already submitted; inspect it before another run')
        response=self.api.request('POST',self.base+f"/items/{self.record['pipelineId']}/jobs/instances?jobType=Pipeline",
            {'executionData':{'parameters':{'mode':'export','freshness_wait_seconds':'0',
                'output_files_path':'Files/TV-Display/validation/production-acceptance'}}})
        self.record['testJobLocation']=response.headers['Location']
        self.record['phase']='ExportTestSubmitted'
        self.save()
        print(json.dumps({'phase':self.record['phase'],'location':self.record['testJobLocation']}))

    def inspect_export_test(self):
        job=self.api.request('GET',self.record['testJobLocation']).json()
        result={'status':job['status'],'jobId':job['id']}
        if job['status']=='Completed':
            root=self.root+'/validation/production-acceptance'
            pointer=self.read(root+'/latest.json')
            manifest=self.read(root+'/'+pointer['manifestPath'])
            marker=self.read(root+'/'+pointer['successPath'])
            if (manifest['status']!='Succeeded' or marker['status']!='Succeeded' or
                    manifest['pipelineRunId']!=job['id'] or len(manifest['images'])!=self.record['imageCount'] or
                    not all(e['passed'] for entries in manifest['freshness'].values() for e in entries)):
                raise RuntimeError('Production acceptance manifest did not pass')
            result.update(passed=True,batchId=manifest['runId'],imageCount=len(manifest['images']),
                freshness=manifest['freshness'],manifestPath=root+'/'+pointer['manifestPath'])
            self.record.update(phase='ExportValidated',exportTest=result)
            self.save()
        elif job['status'] in {'Failed','Cancelled'}:
            result.update(passed=False,failureReason=job.get('failureReason'))
            self.record['exportTest']=result
            self.save()
        print(json.dumps(result))
        return result

    def verify_unchanged_models(self):
        after={c['modelId']:digest(self.api.definition(self.prod,'semanticModels',c['modelId'])) for c in self.settings['reports']}
        if after!=self.record['modelFingerprintsBefore']:
            raise RuntimeError('Model definitions changed since capture; investigate before scheduling')
        self.record['modelDefinitionsUnchanged']=True
        before={i['id'] for i in self.record['beforeInventory'] if i['type']=='SemanticModel'}
        now={i['id'] for i in self.api.inventory(self.prod) if i['type']=='SemanticModel'}
        if before!=now: raise RuntimeError('Semantic-model inventory changed; inspect before scheduling')
        self.save()
        print('PRODUCTION_MODELS_UNCHANGED')

    def publish_accepted_test(self):
        """Publish the byte-verified acceptance batch, without rerendering reports."""
        test=self.record.get('exportTest',{})
        if not test.get('passed'):
            raise RuntimeError('A successful production acceptance run is required')
        prefix='runs/'+test['batchId']
        if not re.fullmatch(r'runs/[A-Za-z0-9_-]{1,100}',prefix):
            raise ValueError('Unsafe accepted batch ID')
        source=self.root+'/validation/production-acceptance'
        manifest=self.read(source+'/'+prefix+'/manifest.json')
        today=datetime.now(timezone.utc).astimezone(ZoneInfo('America/Chicago')).date().isoformat()
        if any(e['expectedDateCentral']!=today or not e['passed']
               for entries in manifest['freshness'].values() for e in entries):
            raise RuntimeError('Acceptance data is no longer from the current Central business date')
        expected={r['imageName'] for r in self.read(self.root+'/config/reports.prod.json')['images']}
        if {r['imageName'] for r in manifest['images']}!=expected:
            raise RuntimeError('Accepted images do not match production configuration')
        latest_path=self.root+'/latest.json'
        if self.utils.fs.exists(latest_path):
            current=self.read(latest_path)
            if current['runId']==manifest['runId']:
                return current
            raise RuntimeError('Production already has another accepted batch; do not overwrite it')
        self.utils.fs.mkdirs(self.root+'/'+prefix+'/images')
        with tempfile.TemporaryDirectory() as directory:
            for index,image in enumerate(manifest['images']):
                relative=image['relativePath']
                if relative!=prefix+'/images/'+image['imageName'] or not re.fullmatch('[A-Za-z0-9][A-Za-z0-9._-]*[.]png',image['imageName']):
                    raise ValueError('Unsafe acceptance image path')
                local=Path(directory)/f'{index}.png'
                if self.utils.fs.cp(source+'/'+relative,local.as_uri(),False) is False:
                    raise RuntimeError('Acceptance image read failed')
                payload=local.read_bytes()
                if len(payload)!=image['bytes'] or hashlib.sha256(payload).hexdigest()!=image['sha256']:
                    raise RuntimeError('Acceptance image hash/size mismatch')
                if self.utils.fs.cp(local.as_uri(),self.root+'/'+relative,False) is False:
                    raise RuntimeError('Production image copy failed')
                verify=Path(directory)/f'{index}-verify.png'
                if self.utils.fs.cp(self.root+'/'+relative,verify.as_uri(),False) is False:
                    raise RuntimeError('Production image read-back failed')
                if hashlib.sha256(verify.read_bytes()).hexdigest()!=image['sha256']:
                    raise RuntimeError('Production image read-back hash differs')
        if self.utils.fs.exists(latest_path):
            raise RuntimeError('Another writer published during acceptance copy; pointer preserved')
        self.write(self.root+'/'+prefix+'/manifest.json',manifest)
        self.write(self.root+'/'+prefix+'/_SUCCESS.json',{'status':'Succeeded','runId':manifest['runId']})
        pointer={'schemaVersion':1,'runId':manifest['runId'],'manifestPath':prefix+'/manifest.json','successPath':prefix+'/_SUCCESS.json'}
        self.write(latest_path,pointer)
        self.record['publishedBatch']={'runId':manifest['runId'],'imageCount':len(manifest['images']),
            'allCopiedHashesVerified':True,'path':self.root+'/'+prefix}
        self.save()
        print(json.dumps(self.record['publishedBatch']))
        return pointer

    def enable_schedule(self):
        if not self.record.get('publishedBatch') or not self.record.get('modelDefinitionsUnchanged'):
            raise RuntimeError('Production export/model verification is required before scheduling')
        if self.record.get('scheduleId'): raise RuntimeError('Schedule already exists; inspect instead of duplicating')
        url=self.base+f"/items/{self.record['pipelineId']}/jobs/Pipeline/schedules"
        if self.api.request('GET',url).json().get('value'):
            raise RuntimeError('Untracked production schedule exists')
        response=self.api.request('POST',url,{'enabled':True,'configuration':{'type':'Daily',
            'startDateTime':datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S'),
            'endDateTime':'9999-12-31T23:59:00','localTimeZoneId':'Central Standard Time','times':['07:00']}})
        schedule=response.json()
        self.record.update(scheduleId=schedule['id'],phase='ProductionExportScheduled')
        self.record['scheduleReadback']=self.api.request('GET',url).json()
        found=next(s for s in self.record['scheduleReadback']['value'] if s['id']==schedule['id'])
        if (not found['enabled'] or found['configuration']['times']!=['07:00'] or
                found['configuration']['localTimeZoneId']!='Central Standard Time'):
            raise RuntimeError('Production schedule read-back differs')
        self.save()
        print(json.dumps({'phase':self.record['phase'],'schedule':self.record['scheduleReadback'],
                          'deliveryEnabled':False}))

    def disable_dev_export_schedule(self):
        if self.record.get('phase')!='ProductionExportScheduled':
            raise RuntimeError('Verified production scheduling is required before dev handoff')
        base=f"https://api.fabric.microsoft.com/v1/workspaces/{self.dev}/items/{self.settings['sourcePipeline']}/jobs/Pipeline/schedules"
        schedules=self.api.request('GET',base).json()['value']
        before={s['id']:s for s in self.record['sourceScheduleBefore']['value']}
        for schedule in schedules:
            if not schedule['enabled']: continue
            if schedule['id'] not in before or schedule['configuration']!=before[schedule['id']]['configuration']:
                raise RuntimeError('Dev schedule changed since capture; inspect before disabling')
            payload={'enabled':False,'configuration':schedule['configuration']}
            if 'executionData' in schedule:
                payload['executionData']=schedule['executionData']
            self.api.request('PATCH',base+'/'+schedule['id'],payload)
        readback=self.api.request('GET',base).json()
        if any(s['enabled'] for s in readback['value']):
            raise RuntimeError('Dev schedule is still enabled')
        self.record['devScheduleReadback']=readback
        self.record['devExportScheduleDisabled']=True
        self.save()
        print('DEV_EXPORT_SCHEDULE_DISABLED')
