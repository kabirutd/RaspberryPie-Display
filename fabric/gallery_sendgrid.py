"""Build a self-only gallery mail plan and a separate SendGrid helper definition.

No network calls, secret reads, or sending occur in this module.
"""
import base64
import copy
import hashlib
import html
import json
import re
from urllib.parse import urlparse


def attachment_plan(payload, metadata, config, *, approved_recipient):
    if config.get('recipients') != [approved_recipient] or config.get('approvedRecipients') != [approved_recipient]:
        raise ValueError('Dev email must be restricted to the approved test recipient')
    if hashlib.sha256(payload).hexdigest() != metadata['htmlSha256']:
        raise ValueError('Gallery attachment hash mismatch')
    filename = metadata['filename']
    if not re.fullmatch(r'[A-Za-z0-9_.-]{1,240}\.html', filename):
        raise ValueError('Unsafe attachment filename')
    body = '<p>Attached is the validated Power BI image gallery. Download the HTML and open it in a browser to use its slider.</p>'
    body += '<p>Batch: ' + html.escape(metadata['batchId']) + '. This is a fixed snapshot; its generation time is not the source-data date.</p>'
    if config.get('galleryUrl'):
        url = config['galleryUrl']
        parsed = urlparse(url)
        if (parsed.scheme != 'https' or parsed.hostname != 'vinsonprocess.sharepoint.com'
                or parsed.username or parsed.port or not parsed.path.startswith('/sites/')
                or config.get('publicationAccepted') is not True
                or config.get('galleryBatchId') != metadata['batchId']):
            raise ValueError('Gallery link must be accepted and match the attached batch')
        if config.get('galleryHtmlSha256') and config['galleryHtmlSha256'] != metadata['htmlSha256']:
            raise ValueError('Published gallery content differs from the attachment')
        body += '<p><a href="' + html.escape(url, quote=True) + '">Download the SharePoint copy</a> and open the HTML in a browser.</p>'
    plan = dict(Subject='Power BI gallery — self-only dev test', HtmlBody=body,
                AttachmentName=filename, AttachmentBase64=base64.b64encode(payload).decode('ascii'))
    if len(json.dumps(plan).encode()) > 7_000_000:
        raise ValueError('Gallery mail plan exceeds the tested notebook exit budget')
    return plan


def helper_definition(original, *, approved_recipient):
    """Clone the known helper contract; keep the existing PL_Email untouched."""
    if not re.fullmatch(r'[A-Za-z0-9._+-]+@[A-Za-z0-9.-]+', approved_recipient):
        raise ValueError('Invalid fixed test recipient')
    original = copy.deepcopy(original)
    actions = original['properties']['activities']
    if [a['name'] for a in actions] != ['GetSendGridKey', 'SendEmail']:
        raise ValueError('Unexpected PL_Email activity contract')
    for action in actions:
        action['policy'].update(secureInput=True, secureOutput=True, retry=0, timeout='0.00:03:00')
    envelope = dict(personalizations=[dict(to=[dict(email=approved_recipient)])],
                    **{'from': dict(email='FabricAlerts@vinsonprocess.com', name='Vinson Fabric Pipeline Alerts')})
    # setProperty serializes values safely; HTML quotes must not be interpolated into JSON.
    expr = "setProperty(json('" + json.dumps(envelope, separators=(',', ':')) + "'),'subject',pipeline().parameters.Subject)"
    expr = "setProperty(" + expr + ",'content',createArray(setProperty(json('{\"type\":\"text/html\"}'),'value',pipeline().parameters.HtmlBody)))"
    attachment = "setProperty(setProperty(json('{\"type\":\"text/html\",\"disposition\":\"attachment\"}'),'filename',pipeline().parameters.AttachmentName),'content',pipeline().parameters.AttachmentBase64)"
    plain = 'string(' + expr + ')'
    attached = 'string(setProperty(' + expr + ",'attachments',createArray(" + attachment + ')))'
    body = '@if(empty(pipeline().parameters.AttachmentBase64),' + plain + ',' + attached + ')'
    actions[1]['typeProperties']['body'] = dict(type='Expression', value=body)
    original['properties']['parameters'] = {
        **{key: dict(type='String', defaultValue='') for key in ['Subject','HtmlBody','AttachmentName','AttachmentBase64']},
        'SEND_ENABLED': dict(type='Bool', defaultValue=False)}
    original['properties']['activities'] = [dict(name='Send_Only_When_Explicitly_Enabled',type='IfCondition',dependsOn=[],
        typeProperties=dict(expression=dict(type='Expression',value='@pipeline().parameters.SEND_ENABLED'),
                            ifTrueActivities=actions,ifFalseActivities=[]))]
    original['properties']['description'] = 'Separate dev gallery mail helper; fixed self-only recipient, attachment support, disabled by default. Original PL_Email and TV pipeline unchanged.'
    return original


def transport_part(plan, index, *, chunk_chars=3_000_000):
    """Bound each pipeline exit below 4 MB without changing the attachment."""
    if type(index) is not int or index not in (0, 1):
        raise ValueError('Expected transport part 0 or 1')
    encoded = plan['AttachmentBase64']
    if not 0 < len(encoded) <= 2 * chunk_chars:
        raise ValueError('Attachment exceeds the two-part transport budget')
    result = copy.deepcopy(plan)
    result['AttachmentBase64'] = encoded[index * chunk_chars:(index + 1) * chunk_chars]
    return dict(mail=result, mailPartIndex=index, mailPartCount=2, mailBase64Length=len(encoded))


def reassemble_parts(parts, expected_sha256):
    if len(parts) != 2 or sorted(p['mailPartIndex'] for p in parts) != [0, 1]:
        raise ValueError('Exactly two distinct transport parts required')
    ordered = sorted(parts, key=lambda p: p['mailPartIndex'])
    first = ordered[0]
    for part in ordered:
        if part['mailPartCount'] != 2 or part['mailBase64Length'] != first['mailBase64Length']:
            raise ValueError('Transport metadata mismatch')
        for key in ['Subject', 'HtmlBody', 'AttachmentName']:
            if part['mail'][key] != first['mail'][key]:
                raise ValueError('Transport mail metadata mismatch')
    encoded = ''.join(part['mail']['AttachmentBase64'] for part in ordered)
    if len(encoded) != first['mailBase64Length']:
        raise ValueError('Transport length mismatch')
    payload = base64.b64decode(encoded, validate=True)
    if hashlib.sha256(payload).hexdigest() != expected_sha256:
        raise ValueError('Reassembled attachment hash mismatch')
    return payload


def mail_pipeline_definition(generation, *, workspace_id, helper_id, connection_id):
    """Build the tested two-part dev transport using current Fabric invocation.

    IDs must be supplied from reviewed environment mappings. This function does
    not publish anything, grant access, or enable a schedule.
    """
    pipeline = copy.deepcopy(generation)
    parameters = pipeline['properties']['parameters']
    parameters['SEND_EMAIL_TEST'] = dict(type='Bool', defaultValue=False)
    first = pipeline['properties']['activities'][0]
    if first['name'] != 'Prepare_Or_Stage_Gallery' or first['type'] != 'TridentNotebook':
        raise ValueError('Unexpected gallery generation contract')
    first['policy'].update(secureInput=True, secureOutput=True, retry=0)
    first['typeProperties']['parameters'].update(
        RETURN_EMAIL_PAYLOAD=dict(type='bool', value=True),
        EMAIL_PAYLOAD_PART=dict(type='int', value=0))
    second = copy.deepcopy(first)
    second.update(name='Read_Gallery_Email_Part_2', dependsOn=[dict(
        activity=first['name'], dependencyConditions=['Succeeded'])])
    second['typeProperties']['parameters'].update(
        EMAIL_PAYLOAD_PART=dict(type='int', value=1),
        BATCH_ID=dict(type='string', value=dict(type='Expression', value=
            "@json(activity('Prepare_Or_Stage_Gallery').output.result.exitValue).batchId")))
    mail = {key: dict(type='Expression', value=
        "@json(activity('Prepare_Or_Stage_Gallery').output.result.exitValue).mail." + key)
        for key in ['Subject', 'HtmlBody', 'AttachmentName']}
    mail['AttachmentBase64'] = dict(type='Expression', value=
        "@concat(json(activity('Prepare_Or_Stage_Gallery').output.result.exitValue).mail.AttachmentBase64,"
        "json(activity('Read_Gallery_Email_Part_2').output.result.exitValue).mail.AttachmentBase64)")
    mail['SEND_ENABLED'] = dict(type='Expression', value='@pipeline().parameters.SEND_EMAIL_TEST')
    invoke = dict(name='Gallery_Email_Helper', type='InvokePipeline', dependsOn=[],
        externalReferences=dict(connection=connection_id),
        policy=dict(timeout='0.00:10:00', retry=0, retryIntervalInSeconds=30,
                    secureInput=True, secureOutput=True),
        typeProperties=dict(parameters=mail, waitOnCompletion=True,
            workspaceId=workspace_id, pipelineId=helper_id, operationType='InvokeFabricPipeline'))
    guard = "@and(equals(json(activity('Prepare_Or_Stage_Gallery').output.result.exitValue).htmlSha256,json(activity('Read_Gallery_Email_Part_2').output.result.exitValue).htmlSha256),equals(json(activity('Prepare_Or_Stage_Gallery').output.result.exitValue).batchId,json(activity('Read_Gallery_Email_Part_2').output.result.exitValue).batchId))"
    pipeline['properties']['activities'] = [first, second, dict(
        name='Verify_Mail_Parts_Match', type='IfCondition',
        dependsOn=[dict(activity=second['name'], dependencyConditions=['Succeeded'])],
        typeProperties=dict(expression=dict(type='Expression', value=guard),
            ifTrueActivities=[invoke], ifFalseActivities=[dict(
                name='Reject_Mismatched_Mail_Parts', type='Fail', typeProperties=dict(
                    errorCode='GALLERY_MAIL_PART_MISMATCH',
                    message='Mail parts refer to different validated galleries'))]))]
    return pipeline


def compact_mail_pipeline_definition(generation, *, workspace_id, helper_id, connection_id):
    """Single bounded result; callers must use the lossless compacting notebook."""
    pipeline = mail_pipeline_definition(generation, workspace_id=workspace_id,
        helper_id=helper_id, connection_id=connection_id)
    first = pipeline['properties']['activities'][0]
    invoke = pipeline['properties']['activities'][2]['typeProperties']['ifTrueActivities'][0]
    invoke['dependsOn'] = [dict(activity=first['name'], dependencyConditions=['Succeeded'])]
    invoke['typeProperties']['parameters']['AttachmentBase64'] = dict(type='Expression', value=
        "@json(activity('Prepare_Or_Stage_Gallery').output.result.exitValue).mail.AttachmentBase64")
    pipeline['properties']['activities'] = [first, invoke]
    return pipeline


def reference_mail_pipeline_definition(generation, *, workspace_id, lakehouse_id,
                                       sender_notebook_id, secret_activity):
    """Dev candidate matching the reference-based sender flow.

    Supply only the reviewed existing mail-key activity, never a credential value.
    The live notebook credential path requires explicit approval before publishing.
    """
    pipeline = copy.deepcopy(generation)
    generate = pipeline['properties']['activities'][0]
    if generate['name'] != 'Prepare_Or_Stage_Gallery':
        raise ValueError('Unexpected generation activity')
    generate['typeProperties']['parameters']['RETURN_EMAIL_PAYLOAD'] = dict(type='bool', value=False)
    pipeline['properties']['parameters']['SEND_EMAIL_TEST'] = dict(type='Bool', defaultValue=False)
    params = dict(ENVIRONMENT=dict(type='string', value=dict(type='Expression', value='@pipeline().parameters.ENVIRONMENT')),
        PUBLICATION_CONFIRMED=dict(type='bool', value=False),
        WORKSPACE_ID=dict(type='string', value=workspace_id),
        LAKEHOUSE_ID=dict(type='string', value=lakehouse_id),
        BATCH_ID=dict(type='string', value=dict(type='Expression', value=
            "@json(activity('Prepare_Or_Stage_Gallery').output.result.exitValue).batchId")),
        HTML_SHA256=dict(type='string', value=dict(type='Expression', value=
            "@json(activity('Prepare_Or_Stage_Gallery').output.result.exitValue).htmlSha256")),
        SEND_ENABLED=dict(type='bool', value=False), SENDGRID_API_KEY=dict(type='string', value=''))
    preview = dict(name='Validate_Gallery_Email_NoSend', type='TridentNotebook', dependsOn=[],
        policy=dict(timeout='0.00:15:00', retry=0, secureInput=True, secureOutput=True),
        typeProperties=dict(notebookId=sender_notebook_id, workspaceId=workspace_id, parameters=params))
    secret = copy.deepcopy(secret_activity)
    if secret.get('name') != 'GetSendGridKey' or secret.get('type') != 'WebActivity':
        raise ValueError('Expected the reviewed existing mail-key activity')
    if secret.get('typeProperties', {}).get('method') != 'GET':
        raise ValueError('Mail credential activity must use the reviewed GET contract')
    secret['dependsOn'] = []
    secret['policy'].update(secureInput=True, secureOutput=True, retry=0, timeout='0.00:03:00')
    live = copy.deepcopy(preview)
    live.update(name='Send_Gallery_Email', dependsOn=[dict(
        activity='GetSendGridKey', dependencyConditions=['Succeeded'])])
    live['typeProperties']['parameters'].update(SEND_ENABLED=dict(type='bool', value=True),
        SENDGRID_API_KEY=dict(type='string', value=dict(type='Expression', value=
            "@activity('GetSendGridKey').output.value")))
    branch = dict(name='Optional_Gallery_Email', type='IfCondition', dependsOn=[dict(
        activity=generate['name'], dependencyConditions=['Succeeded'])], typeProperties=dict(
            expression=dict(type='Expression', value='@pipeline().parameters.SEND_EMAIL_TEST'),
            ifTrueActivities=[secret, live], ifFalseActivities=[preview]))
    pipeline['properties']['activities'] = [generate, branch]
    return pipeline
