"""Dev-first release checks and explicit environment mapping for TV export items.

Schedules and identity permissions are never copied or created here. Receipt paths
and production model IDs remain explicit reviewed dependencies in the config.
"""
import copy
import base64
import json
from collections import Counter
from production_migration import digest, notebook_parameters, set_notebook_parameters, promote_config

ENVIRONMENT_PARAMETERS = {
    'environment', 'config_workspace_id', 'config_lakehouse_id', 'config_files_path',
    'output_workspace_id', 'output_lakehouse_id', 'output_files_path',
}


def pipeline_definition(content):
    """Update code only; copying optional .schedules can recreate target schedules."""
    return {'parts':[{'path':'pipeline-content.json','payloadType':'InlineBase64',
                      'payload':base64.b64encode(json.dumps(content).encode()).decode()}]}


def notebook_for_target(source, values):
    if set(values)-ENVIRONMENT_PARAMETERS:
        raise ValueError('Only environment/storage parameters may change during promotion')
    return set_notebook_parameters(source,values)


def config_for_target(source,workspace,report_map,environment):
    result=promote_config(source,workspace,report_map)
    result['environment']=environment
    return result


def pipeline_for_target(source,parameters,workspace,notebook):
    result=copy.deepcopy(source)
    properties=result['properties']
    activities=properties['activities']
    if len(activities)!=1 or activities[0]['type']!='TridentNotebook':
        raise ValueError('Review new pipeline dependencies before promotion')
    activity=activities[0]
    if activity.get('externalReferences') or set(activity['typeProperties'])-{'notebookId','workspaceId','parameters'}:
        raise ValueError('Identity/connection bindings need a separate reviewed target mapping')
    if set(properties['parameters'])!=set(parameters):
        raise ValueError('Notebook and pipeline parameter contracts differ')
    for key,value in parameters.items():
        properties['parameters'][key]['defaultValue']=value
    properties['parameters']['mode']['defaultValue']='export'
    activity['typeProperties'].update(workspaceId=workspace,notebookId=notebook)
    expected={key:{'value':{'value':f'@string(pipeline().parameters.{key})','type':'Expression'},
                   'type':'string'} for key in parameters}
    expected['pipeline_run_id']={'value':{'value':'@pipeline().RunId','type':'Expression'},'type':'string'}
    if 'pipeline_id' in parameters:
        expected['pipeline_id']={'value':{'value':'@pipeline().Pipeline','type':'Expression'},'type':'string'}
    if activity['typeProperties']['parameters']!=expected:
        raise ValueError('Unexpected notebook activity parameter expressions')
    policy=activity['policy']
    if (properties.get('concurrency')!=1 or policy.get('retry')!=3 or
            policy.get('retryIntervalInSeconds')!=900 or
            policy.get('retryConditions',{}).get('value')!=
            "@contains(activity('Export_Report_Images_To_OneLake').Error.Message, 'TV_DISPLAY_STALE_RETRYABLE:')"):
        raise ValueError('Preserve bounded conditional stale-data retries and concurrency')
    return result


def release_hashes(notebook,pipeline,config):
    cells=[{'type':c['cell_type'],'source':''.join(c['source']).replace('\r\n','\n')}
           for c in notebook['cells'] if 'parameters' not in c.get('metadata',{}).get('tags',[])]
    return {'notebook':digest({'cells':cells,'parameters':notebook_parameters(notebook),
                              'dependencies':notebook.get('metadata',{}).get('dependencies')}),
            'pipeline':digest(pipeline),'config':digest(config)}


def require_tested_dev_release(expected,notebook,pipeline,config,manifest,job_id):
    if release_hashes(notebook,pipeline,config)!=expected:
        raise RuntimeError('Dev artifacts changed after testing; test the new release before promotion')
    if manifest.get('status')!='Succeeded' or manifest.get('environment')!='test' or manifest.get('pipelineRunId')!=job_id:
        raise RuntimeError('A successful run of the actual dev pipeline is required')
    images=manifest.get('images',[])
    names=[r['imageName'] for r in config['images']]
    if len(images)!=len(names) or {r['imageName'] for r in images}!=set(names):
        raise RuntimeError('The validated batch does not contain all configured images')
    freshness=manifest.get('freshness',{})
    expected_checks=[]
    snapshot_checks=set()
    for rule in config['freshnessChecks']:
        for index,watermark in enumerate(rule.get('watermarks',[rule])):
            key=(rule['reportId'],rule['datasetId'],str(watermark.get('name',f'watermark-{index+1}')))
            expected_checks.append(key)
            if watermark.get('sourceSnapshot'):snapshot_checks.add(key)
    if not expected_checks:raise RuntimeError('At least one configured source check must pass')
    for phase in ['beforeExport','beforePublication']:
        entries=freshness.get(phase,[])
        observed=[(e.get('reportId'),e.get('datasetId'),e.get('checkName')) for e in entries]
        if Counter(observed)!=Counter(expected_checks) or not all(e.get('passed') for e in entries):
            raise RuntimeError('Configured source checks must pass before and after rendering')
        if any(not e.get('sourceVerification',{}).get('passed') for e,key in zip(entries,observed) if key in snapshot_checks):
            raise RuntimeError('The dev test must exercise the configured source receipt checks')
    return expected
