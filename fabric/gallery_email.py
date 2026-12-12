"""Optional snapshot mail preparation and injectable Graph transport.

The notebook does not call the transport. Sending is disabled in its parameters.
Never put the interactive slider in the email body; attach it as a fixed copy.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
from email.message import EmailMessage
from email.policy import SMTP
from urllib.parse import quote, urlparse


def address(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", value):
        raise ValueError("Invalid email address")
    return value.lower()


def prepare_email(payload, metadata, config):
    mode = config.get("mode", "attachment")
    if mode not in {"attachment", "link", "both"}:
        raise ValueError("Email mode must be attachment, link, or both")
    sender = address(config.get("sender", ""))
    recipients = sorted({address(v) for v in config.get("recipients", [])})
    approved = {address(v) for v in config.get("approvedRecipients", [])}
    if not recipients or not set(recipients) <= approved:
        raise ValueError("Every recipient must be explicitly approved for every image")
    if hashlib.sha256(payload).hexdigest() != metadata["htmlSha256"]:
        raise ValueError("Email attachment differs from the validated gallery")
    name = metadata["filename"]
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,240}\.html", name):
        raise ValueError("Unsafe attachment filename")
    subject = config.get("subject", "Power BI report snapshots — " + metadata["dateCentral"])
    if not isinstance(subject, str) or not 1 <= len(subject) <= 200 or any(c in subject for c in "\r\n"):
        raise ValueError("Invalid email subject")
    body = ("Power BI report snapshots\n\n"
            f"Generated (Central): {metadata['generatedCentral']}\n"
            f"Source status: {metadata['freshnessStatus']}\n"
            f"Reports: {metadata['imageCount']}\n\n"
            "Generation time is not the source-data date. Review the source evidence in the gallery.\n")
    if mode in {"link", "both"}:
        url = config.get("galleryUrl", "")
        parsed = urlparse(url)
        if (parsed.scheme != "https" or parsed.hostname != "vinsonprocess.sharepoint.com"
                or parsed.username or not parsed.path.startswith("/sites/")
                or config.get("publicationAccepted") is not True):
            raise ValueError("Link email requires an accepted private SharePoint gallery")
        body += "\nOpen the approved gallery: " + url + "\n"
    if mode in {"attachment", "both"}:
        body += ("\nThe attached HTML is a fixed copy containing all report images. "
                 "Open it in a browser to use the slider; it does not update automatically. "
                 "Share it only with approved readers. Company email security may block HTML attachments.\n")
    message = EmailMessage(policy=SMTP)
    message["From"], message["To"], message["Subject"] = sender, ", ".join(recipients), subject
    message.set_content(body)
    attachment = payload if mode in {"attachment", "both"} else None
    if attachment:
        message.add_attachment(attachment, maintype="text", subtype="html", filename=name)
    key_fields = dict(sender=sender, recipients=recipients, mode=mode,
                      htmlSha256=metadata["htmlSha256"], subject=subject,
                      galleryUrl=config.get("galleryUrl") if mode in {"link", "both"} else None)
    key = hashlib.sha256(json.dumps(key_fields, sort_keys=True).encode()).hexdigest()
    message["X-Gallery-Delivery-Key"] = key
    eml = message.as_bytes()
    if len(eml) > int(config.get("maxMimeBytes", 20 * 1024 * 1024)):
        raise ValueError("Email exceeds configured MIME size limit; use link mode")
    return dict(status="EmailPreviewOnly", sender=sender, recipients=recipients,
                subject=subject, body=body, attachment=attachment,
                attachmentName=name if attachment else None, mode=mode,
                deliveryKey=key, mime=eml, mimeBytes=len(eml))


class GraphEmail:
    """Transport candidate; only offline mocks tested, no live mail sent.

    Checkpoint must implement an ATOMIC claim(key, record) and save(key, record).
    A claimed or ambiguous key is never automatically sent again. Reconciliation
    needs an operator and mailbox evidence; do not just clear its checkpoint.
    """

    def __init__(self, token_provider, checkpoint, *, enabled=False, session=None):
        if not isinstance(enabled, bool):
            raise ValueError("Email enabled must be a Boolean")
        self.enabled, self.token_provider, self.checkpoint = enabled, token_provider, checkpoint
        self.session = session

    def submit(self, plan):
        if not self.enabled:
            return {"status": "EmailDisabled", "sent": False}
        if self.session is None:
            import requests
            self.session = requests.Session()
        sender = address(plan["sender"])
        root = "https://graph.microsoft.com/v1.0/users/" + quote(sender, safe="")
        key = plan["deliveryKey"]
        state = dict(status="Claimed", deliveryKey=key, sent=False)
        if not self.checkpoint.claim(key, state):
            raise RuntimeError("Delivery key already claimed; reconcile before another attempt")

        def call(path, body=None):
            response = self.session.request("POST", root + path, json=body,
                headers={"Authorization": "Bearer " + self.token_provider()},
                timeout=60, allow_redirects=False)
            if response.status_code not in {200, 201, 202}:
                raise RuntimeError(f"Mail API failed (HTTP {response.status_code})")
            return response

        try:
            draft = dict(subject=plan["subject"], body=dict(contentType="Text", content=plan["body"]),
                toRecipients=[dict(emailAddress=dict(address=a)) for a in plan["recipients"]],
                internetMessageHeaders=[dict(name="X-Gallery-Delivery-Key", value=key)])
            draft_response = call("/messages", draft)
            message_id = quote(draft_response.json()["id"], safe="")
            state.update(status="DraftCreated", messageId=draft_response.json()["id"])
            self.checkpoint.save(key, state.copy())
            payload = plan["attachment"]
            if payload and len(payload) < 3_000_000:
                call(f"/messages/{message_id}/attachments", {
                    "@odata.type": "#microsoft.graph.fileAttachment", "name": plan["attachmentName"],
                    "contentType": "text/html", "contentBytes": base64.b64encode(payload).decode()})
            elif payload:
                upload = call(f"/messages/{message_id}/attachments/createUploadSession", {
                    "AttachmentItem": {"attachmentType": "file", "name": plan["attachmentName"], "size": len(payload)}})
                url = upload.json()["uploadUrl"]
                parsed = urlparse(url)
                if parsed.scheme != "https" or parsed.hostname != "outlook.office.com":
                    raise RuntimeError("Unexpected Outlook upload host")
                chunk_size = 10 * 320 * 1024
                for offset in range(0, len(payload), chunk_size):
                    chunk = payload[offset:offset + chunk_size]
                    response = self.session.request("PUT", url, data=chunk, timeout=60,
                        allow_redirects=False, headers={"Content-Type": "application/octet-stream",
                            "Content-Length": str(len(chunk)),
                            "Content-Range": f"bytes {offset}-{offset+len(chunk)-1}/{len(payload)}"})
                    expected = {201} if offset + len(chunk) == len(payload) else {200}
                    if response.status_code not in expected:
                        raise RuntimeError(f"Mail attachment upload failed (HTTP {response.status_code})")
            state.update(status="SendAttempting")
            self.checkpoint.save(key, state.copy())
            response = call(f"/messages/{message_id}/send")
            if response.status_code != 202:
                raise RuntimeError("Unexpected send acknowledgement; reconciliation required")
            state.update(status="SubmittedToGraph", sent=False, serverAccepted=True)
            self.checkpoint.save(key, state.copy())
            # 202 is server acceptance, never proof of delivery to stakeholders.
            return state
        except Exception:
            state.update(status="NeedsReconciliation", sent=False)
            self.checkpoint.save(key, state.copy())
            raise RuntimeError("Email operation unresolved; inspect private checkpoint before retrying") from None
