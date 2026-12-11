"""Build the parameterized deployment notebook and wire an existing export pipeline.

No cloud calls, credentials, or schedules are created by this module.
"""
import base64
import copy
import json
from pathlib import Path
from pisignage_deploy import PARAMETERS

HERE = Path(__file__).resolve().parent
EXPORT = 'Export_Report_Images_To_OneLake'
DELIVERY = 'NB_PiSignage_Deploy'


def notebook(parameters):
    values = {**PARAMETERS, **parameters}
    def cell(source, tags=None):
        return {'cell_type':'code', 'metadata':{'tags':tags or []}, 'source':source.splitlines(True),
                'execution_count':None, 'outputs':[]}
    dependency = (HERE/'pisignage_delivery.py').read_text(encoding='utf-8-sig')
    runtime = (HERE/'pisignage_deploy.py').read_text(encoding='utf-8-sig')
    cleanup = (HERE/'pisignage_cleanup.py').read_text(encoding='utf-8-sig')
    return {'nbformat':4, 'nbformat_minor':5,
            'metadata':{'kernelspec':{'name':'synapse_pyspark','display_name':'Synapse PySpark'},
                        'language_info':{'name':'python'}},
            'cells':[
                {'cell_type':'markdown','metadata':{},'source':['# piSignage deployment\n',
                 'Explicit environment and OneLake paths; validated batches only.\n',
                 'DRY_RUN is Boolean. Passwords come from the approved Fabric connection.\n',
                 'Cleanup keeps two accepted batches and verified recovery PNGs; uncertain writes require reconciliation.\n']},
                cell(''.join(f'{k} = {v!r}\n' for k,v in values.items()), ['parameters']),
                cell('import sys, types\n_delivery_dependency = types.ModuleType("pisignage_delivery")\n'
                     + 'exec('+repr(dependency)+', _delivery_dependency.__dict__)\n'
                     + 'sys.modules["pisignage_delivery"] = _delivery_dependency\n'
                     + '_cleanup_dependency = types.ModuleType("pisignage_cleanup")\n'
                     + 'exec('+repr(cleanup)+', _cleanup_dependency.__dict__)\n'
                     + 'sys.modules["pisignage_cleanup"] = _cleanup_dependency\n'),
                cell(runtime),
                cell('import notebookutils\nresult = run_deployment(notebookutils, {k: globals()[k] for k in PARAMETERS})\n'
                     + 'print(json.dumps(result))\nnotebookutils.notebook.exit(json.dumps(result))\n')]}


def pipeline(content, notebook_id, workspace_id, target, email_template, email_pipeline_id):
    result = copy.deepcopy(content)
    props = result['properties']
    # Updating our tracked activities is repeatable; leave unrelated activities untouched.
    own = {DELIVERY, 'Stale_Data_Notice'} | {f'{kind}_{who}' for kind in ('Export_Failed','Delivery_Failed') for who in ('Watchdog','Kabir','Propagate')}
    activities = props['activities'] = [a for a in props['activities'] if a['name'] not in own]
    if len([a for a in activities if a['name']==EXPORT]) != 1:
        raise ValueError('Expected exactly one export activity')
    props['concurrency'] = 1
    params = props.setdefault('parameters',{})
    for k in ('freshness_required','freshness_retry_enabled'):
        params[k]['defaultValue'] = 'true'
    additions = {
        'freshness_override':('Bool',False), 'freshness_override_reason':('String',''),
        'freshness_final_fallback_enabled':('Bool',False), 'freshness_final_fallback_max_age_days':('Int',2),
        'stale_notice_enabled':('Bool',True),
        'pisignage_dry_run':('Bool',True), 'pisignage_enabled':('Bool',True),
        'pisignage_base_url':('String',target['BASE_URL']), 'pisignage_username':('String',target['USERNAME']),
        'pisignage_connection_id':('String',target['CREDENTIAL_CONNECTION_ID']),
        'pisignage_playlist':('String',target['PLAYLIST_NAME']), 'pisignage_group':('String',target['GROUP_NAME']),
        'pisignage_group_id':('String',target['GROUP_ID']),
        'pisignage_players_json':('String',target['EXPECTED_PLAYER_NAMES_JSON']),
        'pisignage_slide_seconds':('Int',20), 'pisignage_max_age_hours':('Int',12),
        'pisignage_deploy_group':('Bool',target.get('DEPLOY_GROUP',True)),
        'pisignage_allowed_group_ids_json':('String',target.get('ALLOWED_PLAYLIST_GROUP_IDS_JSON','[]')),
        'pisignage_state_files_path':('String',target.get('STATE_FILES_PATH','Files/TV-Display')),
        'pisignage_cleanup_enabled':('Bool',True), 'pisignage_cleanup_keep_batches':('Int',2),
        'pisignage_cleanup_max_delete_files':('Int',50),
        'failure_watchdog_email':('String','FabricWatchdog@vinsonprocess.com'),
        'failure_owner_email':('String','mohammad.kabir@vinsonprocess.com'),
    }
    for name,(kind,value) in additions.items():
        params[name] = {'type':kind,'defaultValue':value}
    def expression(value, kind='string'):
        return {'value':{'value':value,'type':'Expression'},'type':kind}
    mapping = {
        'FRESHNESS_OVERRIDE':expression("@or(pipeline().parameters.freshness_override,contains(createArray('false','no','0'),toLower(trim(string(pipeline().parameters.freshness_required)))))",'bool'),
        'FRESHNESS_OVERRIDE_REASON':expression("@if(and(contains(createArray('false','no','0'),toLower(trim(string(pipeline().parameters.freshness_required)))),empty(trim(string(pipeline().parameters.freshness_override_reason)))),'Manual recovery: freshness_required=false',string(pipeline().parameters.freshness_override_reason))"),
        'FRESHNESS_FINAL_FALLBACK_ENABLED':expression('@pipeline().parameters.freshness_final_fallback_enabled','bool'),
        'FRESHNESS_FINAL_FALLBACK_MAX_AGE_DAYS':expression('@int(pipeline().parameters.freshness_final_fallback_max_age_days)','int'),
        'ENABLED':expression("@and(equals(pipeline().parameters.mode,'export'),pipeline().parameters.pisignage_enabled)",'bool'),
        'DRY_RUN':expression('@pipeline().parameters.pisignage_dry_run','bool'),
        'ENVIRONMENT':expression('@pipeline().parameters.environment'),
        'SOURCE_WORKSPACE_ID':expression('@pipeline().parameters.output_workspace_id'),
        'SOURCE_LAKEHOUSE_ID':expression('@pipeline().parameters.output_lakehouse_id'),
        'SOURCE_FILES_PATH':expression('@pipeline().parameters.output_files_path'),
        'REPORT_CONFIG_PATH':expression('@pipeline().parameters.config_files_path'),
        'RUN_ID':expression("@if(equals(pipeline().parameters.mode,'export'),string(json(activity('"+EXPORT+"').output.result.exitValue).runId),'')"),
        'PIPELINE_RUN_ID':expression('@pipeline().RunId'),
        'DEPLOY_GROUP':expression('@pipeline().parameters.pisignage_deploy_group','bool'),
        'CLEANUP_ENABLED':expression('@pipeline().parameters.pisignage_cleanup_enabled','bool'),
        'CLEANUP_KEEP_BATCHES':expression('@pipeline().parameters.pisignage_cleanup_keep_batches','int'),
        'CLEANUP_MAX_DELETE_FILES':expression('@pipeline().parameters.pisignage_cleanup_max_delete_files','int'),
        'STATE_FILES_PATH':expression('@string(pipeline().parameters.pisignage_state_files_path)'),
        'ALLOWED_PLAYLIST_GROUP_IDS_JSON':expression('@string(pipeline().parameters.pisignage_allowed_group_ids_json)'),
    }
    aliases={'BASE_URL':'base_url','USERNAME':'username','CREDENTIAL_CONNECTION_ID':'connection_id',
             'PLAYLIST_NAME':'playlist','GROUP_NAME':'group','GROUP_ID':'group_id',
             'EXPECTED_PLAYER_NAMES_JSON':'players_json','SLIDE_SECONDS':'slide_seconds','MAX_SOURCE_AGE_HOURS':'max_age_hours'}
    for key,suffix in aliases.items():
        numeric=key in {'SLIDE_SECONDS','MAX_SOURCE_AGE_HOURS'}
        mapping[key]=expression(('@int(' if numeric else '@string(')+'pipeline().parameters.pisignage_'+suffix+')','int' if numeric else 'string')
    activities.append({'name':DELIVERY,'type':'TridentNotebook',
        'dependsOn':[{'activity':EXPORT,'dependencyConditions':['Succeeded']}],
        'policy':{'timeout':'0.01:00:00','retry':0,'retryIntervalInSeconds':60,'secureInput':True,'secureOutput':True},
        'typeProperties':{'workspaceId':workspace_id,'notebookId':notebook_id,'parameters':mapping}})
    # Each failure path sends to the existing single-recipient mail pipeline twice.
    # Completed dependencies let the second recipient run even if the first send fails.
    # Final Fail preserves the pipeline's Failed status after successful alert handling.
    for kind,source in [('Export_Failed',EXPORT),('Delivery_Failed',DELIVERY)]:
        previous = source
        for index,(who,address) in enumerate([('Watchdog','FabricWatchdog@vinsonprocess.com'),('Kabir','mohammad.kabir@vinsonprocess.com')]):
            alert=copy.deepcopy(email_template)
            alert['name']=kind+'_'+who
            alert['dependsOn']=[{'activity':previous,'dependencyConditions':['Failed' if index==0 else 'Completed']}]
            alert['policy'].update(retry=0,secureInput=True,secureOutput=True)
            tp=alert['typeProperties'];tp.update(workspaceId=workspace_id,pipelineId=email_pipeline_id,waitOnCompletion=True)
            tp['parameters']={
                'ToEmail':{'type':'Expression','value':'@pipeline().parameters.' + ('failure_watchdog_email' if who=='Watchdog' else 'failure_owner_email')},
                'Subject':{'type':'Expression','value':"@concat('[TV export ',pipeline().parameters.environment,'] "+source+" failed')"},
                'HtmlBody':{'type':'Expression','value':"<h2>TV display pipeline failed</h2><p>Environment: @{pipeline().parameters.environment}</p><p>Activity: "+source+"</p><p>Pipeline run: @{pipeline().RunId}</p><p>Central time: @{convertTimeZone(utcNow(),'UTC','Central Standard Time')}</p><p><a href='https://app.fabric.microsoft.com/groups/"+workspace_id+"/pipelines/@{pipeline().Pipeline}/monitoring'>Open pipeline monitoring</a></p><p>Export: final failure after configured retries. Delivery: automatic mutation retries are disabled; inspect the private checkpoint before rerunning.</p><p>Previous image assets are retained. If delivery failed after playlist update, the playlist or deployment may need reconciliation; do not assume rollback occurred. Error details are available in the secured run log.</p>"}}
            activities.append(alert);previous=alert['name']
        activities.append({'name':kind+'_Propagate','type':'Fail',
            'dependsOn':[{'activity':previous,'dependencyConditions':['Completed']}],
            'typeProperties':{'errorCode':'TV_DISPLAY_'+kind.upper(),
                              'message':'TV display activity failed; inspect secured run logs and notification activity results.'}})
    notices=[]
    for who in ('Watchdog','Kabir'):
        alert=copy.deepcopy(email_template);alert['name']='Stale_Data_'+who
        alert['dependsOn']=[] if not notices else [{'activity':notices[-1]['name'],'dependencyConditions':['Completed']}]
        alert['policy'].update(retry=0,secureInput=True,secureOutput=True)
        alert['typeProperties'].update(workspaceId=workspace_id,pipelineId=email_pipeline_id,waitOnCompletion=True)
        alert['typeProperties']['parameters']={
            'ToEmail':{'type':'Expression','value':'@pipeline().parameters.'+('failure_watchdog_email' if who=='Watchdog' else 'failure_owner_email')},
            'Subject':{'type':'Expression','value':"@concat('[TV export ',pipeline().parameters.environment,'] Published with older Warehouse data')"},
            'HtmlBody':{'type':'Expression','value':"<h2>TV images published with older Warehouse data</h2><p>The final bounded morning attempt used the approved two-day Central calendar-date fallback. Freshness did not pass. Inspect the immutable manifest for the observed Warehouse date and both checks. OTD dates are advisory under the approved Warehouse-only policy.</p><p>Run: @{pipeline().RunId}</p><p>Batch: @{json(activity('Export_Report_Images_To_OneLake').output.result.exitValue).runId}</p><p>Delivery/API acceptance does not confirm player download or physical playback.</p>"}}
        notices.append(alert)
    activities.append({'name':'Stale_Data_Notice','type':'IfCondition',
        'dependsOn':[{'activity':DELIVERY,'dependencyConditions':['Succeeded']}],
        'typeProperties':{'expression':{'type':'Expression','value':"@and(pipeline().parameters.stale_notice_enabled,equals(json(activity('Export_Report_Images_To_OneLake').output.result.exitValue).freshnessStatus,'PublishedWithStaleData'))"},
                          'ifTrueActivities':notices,'ifFalseActivities':[]}})
    return result


def definition(nb):
    return {'format':'ipynb','parts':[{'path':'notebook-content.ipynb','payloadType':'InlineBase64',
           'payload':base64.b64encode(json.dumps(nb).encode()).decode()}]}
