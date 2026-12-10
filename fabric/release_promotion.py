"""Dev-first release checks and explicit environment mapping for TV export items.

Schedules and identity permissions are never copied or created here. Receipt paths
and production model IDs remain explicit reviewed dependencies in the config.
"""
import copy
import base64
import json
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
    for phase in ['beforeExport','beforePublication']:
        entries=freshness.get(phase,[])
        if len(entries)!=4 or not all(e.get('passed') for e in entries):
            raise RuntimeError('Four source checks must pass before and after rendering')
        eps=[e for e in entries if e.get('checkName')=='eps-planning-load']
        if len(eps)!=1 or not eps[0].get('sourceVerification',{}).get('passed'):
            raise RuntimeError('The dev test must exercise the real EPS source receipt check')
    return expected
