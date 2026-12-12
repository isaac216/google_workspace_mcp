"""A send may only go out if its arguments show everything in it.

The person approving a send sees the tool's arguments. Recipients taken from a
thread, an inherited subject, or a forwarded message named only by its ID would
go out without anyone having seen them.
"""

import base64
import os
import sys
from email import policy
from email.parser import BytesParser
from unittest.mock import Mock

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from core.utils import UserInputError
from gmail import gmail_tools

USER = "me@example.com"


def _guarded_send():
    """The send tool as it runs in production, below authentication only."""
    fn = getattr(gmail_tools.send_gmail_message, "fn", gmail_tools.send_gmail_message)
    while not getattr(fn, "checks_visible_send", False) or getattr(
        getattr(fn, "__wrapped__", None), "checks_visible_send", False
    ):
        fn = fn.__wrapped__
    return fn


send = _guarded_send()


def _b64(text):
    return base64.urlsafe_b64encode(text.encode()).decode()


def _message(subject="Q3 合約", attachments=("合約.pdf",)):
    parts = [
        {"mimeType": "text/plain", "filename": "", "body": {"data": _b64("secret")}}
    ]
    for i, name in enumerate(attachments):
        parts.append(
            {
                "mimeType": "application/pdf",
                "filename": name,
                "body": {"attachmentId": f"a{i}", "size": 3},
            }
        )
    headers = [
        {"name": "Subject", "value": subject},
        {"name": "From", "value": "vendor@example.com"},
        {"name": "To", "value": f"{USER}, boss@example.com"},
        {"name": "Cc", "value": "stranger@evil.example"},
        {"name": "Message-ID", "value": "<p@x>"},
    ]
    return {
        "id": "m1",
        "payload": {"mimeType": "multipart/mixed", "headers": headers, "parts": parts},
    }


def _service(message=None):
    service = Mock()
    message = message or _message()
    messages = service.users().messages()
    messages.get().execute.return_value = message
    messages.attachments().get().execute.return_value = {"data": _b64("pdf"), "size": 3}
    messages.send().execute.return_value = {"id": "sent"}
    service.users().threads().get().execute.return_value = {"messages": [message]}
    service.users().settings().sendAs().list().execute.return_value = {"sendAs": []}
    messages.send.reset_mock()
    return service, messages.send


def _sent(send_mock):
    raw = send_mock.call_args.kwargs["body"]["raw"]
    return BytesParser(policy=policy.default).parsebytes(
        base64.urlsafe_b64decode(raw + "==")
    )


async def _refused(match, message=None, **kwargs):
    service, send_mock = _service(message)
    with pytest.raises(UserInputError, match=match):
        await send(service, user_google_email=USER, include_signature=False, **kwargs)
    send_mock.assert_not_called()


@pytest.mark.asyncio
async def test_reply_all_is_refused_even_with_recipients():
    await _refused("reply_all", thread_id="t1", body="ok", reply_all=True)
    await _refused(
        "reply_all",
        thread_id="t1",
        body="ok",
        reply_all=True,
        to="vendor@example.com",
        subject="Re: Q3 合約",
    )


@pytest.mark.asyncio
async def test_recipient_and_subject_must_be_given():
    await _refused("'subject'", thread_id="t1", body="ok", to="vendor@example.com")
    await _refused(
        "Nothing was sent. Pass 'to'", thread_id="t1", body="ok", subject="Re: Q3 合約"
    )
    await _refused("'subject'", forward_message_id="m1", to="a@example.com")


@pytest.mark.asyncio
async def test_forward_must_name_the_message_and_its_attachments():
    base = dict(forward_message_id="m1", to="a@example.com", subject="Fwd: 週報")
    await _refused("Q3 合約", **base)
    await _refused("Q3 合約", **base, original_subject="週報")
    await _refused("合約.pdf", **base, original_subject="Q3 合約")
    await _refused(
        "合約.pdf", **base, original_subject="Q3 合約", original_attachments=["x.pdf"]
    )


@pytest.mark.asyncio
async def test_quoting_must_name_the_message():
    base = dict(thread_id="t1", to="a@example.com", subject="Re: hi", body="ok")
    await _refused("Q3 合約", **base, quote_original=True)


@pytest.mark.asyncio
async def test_visible_reply_goes_out_to_exactly_the_shown_recipients():
    service, send_mock = _service()
    await send(
        service,
        user_google_email=USER,
        thread_id="t1",
        to="vendor@example.com",
        subject="Re: Q3 合約",
        body="ok",
        include_signature=False,
    )
    message = _sent(send_mock)
    assert message["To"] == "vendor@example.com"
    assert message["Cc"] is None and message["Bcc"] is None


@pytest.mark.asyncio
async def test_visible_forward_goes_out():
    service, send_mock = _service()
    await send(
        service,
        user_google_email=USER,
        forward_message_id="m1",
        to="a@example.com",
        subject="Fwd: Q3 合約",
        original_subject="Q3 合約",
        original_attachments=["合約.pdf"],
        include_signature=False,
    )
    message = _sent(send_mock)
    assert message["To"] == "a@example.com" and message["Cc"] is None
    assert [p.get_filename() for p in message.iter_attachments()] == ["合約.pdf"]


@pytest.mark.asyncio
async def test_plain_new_message_needs_no_lookup():
    service, send_mock = _service()
    service.users().messages().get.reset_mock()
    await send(
        service,
        user_google_email=USER,
        to="a@example.com",
        subject="hi",
        body="ok",
        include_signature=False,
    )
    service.users().messages().get.assert_not_called()
    send_mock.assert_called()
