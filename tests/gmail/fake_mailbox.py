"""A Gmail service mock that answers from real MIME messages.

Drafts and messages are given as ``EmailMessage`` objects and served in the
shapes the API uses (``full`` and ``raw``), so a test sees what a tool would
read from Gmail. Writes are ordinary mocks to assert on.
"""

import base64
from email.message import EmailMessage
from email.parser import BytesParser
from email.policy import default
from typing import Dict, Optional
from unittest.mock import Mock


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii")


def parse_raw(body: dict) -> EmailMessage:
    """Decode the MIME message in a drafts.update/create or messages.send body."""
    raw = body.get("raw") or body["message"]["raw"]
    return BytesParser(policy=default).parsebytes(base64.urlsafe_b64decode(raw))


def _payload(part: EmailMessage, files: Dict[str, bytes]) -> dict:
    payload = {
        "mimeType": part.get_content_type(),
        "filename": part.get_filename() or "",
        "headers": [{"name": k, "value": str(v)} for k, v in part.items()],
        "body": {"size": 0},
    }
    if part.get_content_type() == "message/rfc822":
        inner = part.get_content()
        data = inner.as_bytes()
        payload["parts"] = [_payload(inner, files)]
    elif part.is_multipart():
        payload["parts"] = [_payload(child, files) for child in part.iter_parts()]
        return payload
    else:
        data = part.get_payload(decode=True)
    if part.get_content_maintype() == "text" and not part.get_filename():
        payload["body"] = {"size": len(data), "data": b64url(data)}
    else:
        attachment_id = f"att-{len(files)}"
        files[attachment_id] = data
        payload["body"] = {"size": len(data), "attachmentId": attachment_id}
    return payload


def fake_gmail(
    *,
    draft: Optional[EmailMessage] = None,
    draft_message_id: str = "m1",
    messages: Optional[Dict[str, EmailMessage]] = None,
) -> Mock:
    """Serve ``draft`` as draft 'r1' and ``messages`` by ID, all in thread 't1'."""
    service = Mock()
    files: Dict[str, bytes] = {}

    def resource(message_id, message, message_format):
        answer = {"id": message_id, "threadId": "t1", "labelIds": ["INBOX"]}
        # Round-trip, so headers read as the API returns them after a save.
        source = message.as_bytes()
        if message_format == "raw":
            return {**answer, "raw": b64url(source)}
        parsed = BytesParser(policy=default).parsebytes(source)
        return {**answer, "payload": _payload(parsed, files)}

    def request(answer):
        return Mock(execute=Mock(return_value=answer))

    drafts = service.users().drafts()
    drafts.get.side_effect = lambda userId, id, format: request(
        {"id": id, "message": resource(draft_message_id, draft, format)}
    )
    for method in (drafts.update, drafts.create):
        method.return_value.execute.return_value = {
            "id": "r1",
            "message": {"id": "m2", "threadId": "t1"},
        }

    api = service.users().messages()
    stored = messages or {}
    api.get.side_effect = lambda userId, id, format, **kwargs: request(
        resource(id, stored[id], format)
    )
    api.attachments().get.side_effect = lambda userId, messageId, id: request(
        {"data": b64url(files[id]), "size": len(files[id])}
    )
    api.send.return_value.execute.return_value = {"id": "sent"}
    service.users().threads().get.side_effect = lambda userId, id, **kwargs: request(
        {
            "id": id,
            "messages": [resource(key, value, "full") for key, value in stored.items()],
        }
    )
    service.users().settings().sendAs().list().execute.return_value = {
        "sendAs": [
            {
                "sendAsEmail": "user@example.com",
                "isDefault": True,
                "isPrimary": True,
                "signature": "<b>My Signature</b>",
            }
        ]
    }
    return service
