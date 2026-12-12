"""Tests for list_gmail_drafts, update_gmail_draft and delete_gmail_draft."""

import base64
import inspect
import os
import sys
from email.message import EmailMessage
from email.parser import BytesParser
from email.policy import SMTP, default
from unittest.mock import Mock

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from core.utils import UserInputError
from gmail import gmail_tools

USER = "user@example.com"
PDF = b"%PDF-1.4 \x00\xff binary"


def _unwrap(tool):
    fn = tool.fn if hasattr(tool, "fn") else tool
    while hasattr(fn, "__wrapped__"):
        fn = fn.__wrapped__
    return fn


update_gmail_draft = _unwrap(gmail_tools.update_gmail_draft)
delete_gmail_draft = _unwrap(gmail_tools.delete_gmail_draft)
list_gmail_drafts = _unwrap(gmail_tools.list_gmail_drafts)


def _reply_draft() -> bytes:
    """A reply draft with an inline image, a PDF, a .txt file and an attached email."""
    m = EmailMessage(policy=SMTP)
    m["From"] = "王小明 <user@example.com>"
    m["To"] = "Alice <alice@example.com>"
    m["Cc"] = "carol@example.com"
    m["Subject"] = "Re: 報價單"
    m["In-Reply-To"] = "<parent@example.com>"
    m["References"] = "<root@example.com> <parent@example.com>"
    m.set_content("舊的內文\n")
    m.add_alternative('<p>舊的內文</p><img src="cid:logo">', subtype="html")
    m.get_body(preferencelist=("html",)).add_related(
        b"\x89PNG", "image", "png", cid="<logo>"
    )
    m.add_attachment(PDF, maintype="application", subtype="pdf", filename="報價.pdf")
    m.add_attachment("attached text", filename="notes.txt")
    inner = EmailMessage(policy=SMTP)
    inner["Subject"] = "inner mail"
    inner.set_content("inner body, not the draft's")
    m.add_attachment(inner)
    return m.as_bytes()


def _service(source: bytes, message_id="m1", thread_id="t1"):
    service = Mock()
    drafts = service.users().drafts()
    drafts.get().execute.return_value = {
        "id": "r1",
        "message": {
            "id": message_id,
            "threadId": thread_id,
            "raw": base64.urlsafe_b64encode(source).decode().rstrip("="),
        },
    }
    drafts.update().execute.return_value = {"id": "r1", "message": {"id": "m2"}}
    service.users().settings().sendAs().list().execute.return_value = {
        "sendAs": [
            {
                "sendAsEmail": USER,
                "isDefault": True,
                "isPrimary": True,
                "signature": "<b>My Signature</b>",
            }
        ]
    }
    drafts.update.reset_mock()
    drafts.delete.reset_mock()
    return service, drafts


def _sent(drafts):
    body = drafts.update.call_args.kwargs["body"]["message"]
    raw = base64.urlsafe_b64decode(body["raw"])
    return body, BytesParser(policy=default).parsebytes(raw)


def _text(message, subtype):
    part = message.get_body(preferencelist=(subtype,))
    return part.get_content()


@pytest.mark.asyncio
async def test_subject_only_edit_keeps_everything_else():
    service, drafts = _service(_reply_draft())
    result = await update_gmail_draft(
        service, USER, "r1", "m1", subject="Re: 報價單（修正）"
    )

    body, message = _sent(drafts)
    assert body["threadId"] == "t1"
    assert message["Subject"] == "Re: 報價單（修正）"
    assert len(message.get_all("Subject")) == 1
    assert message["To"] == "Alice <alice@example.com>"
    assert message["Cc"] == "carol@example.com"
    assert message["From"] == "王小明 <user@example.com>"
    assert "舊的內文" in _text(message, "plain")
    assert "舊的內文" in _text(message, "html")
    assert "m2" in result


@pytest.mark.asyncio
async def test_new_body_replaces_text_and_keeps_thread_headers_and_attachments():
    service, drafts = _service(_reply_draft())
    await update_gmail_draft(
        service, USER, "r1", "m1", body="第一行\n第二行", include_signature=False
    )

    _, message = _sent(drafts)
    plain, html = _text(message, "plain"), _text(message, "html")
    assert "第一行" in plain and "第二行" in plain and "舊的內文" not in plain
    assert "第一行" in html and "舊的內文" not in html
    assert message["Subject"] == "Re: 報價單"
    assert message["In-Reply-To"] == "<parent@example.com>"
    assert message["References"] == "<root@example.com> <parent@example.com>"
    assert "My Signature" not in plain + html

    attached = {p.get_filename(): p for p in message.iter_attachments()}
    assert attached["報價.pdf"].get_content() == PDF
    assert attached["notes.txt"].get_content().strip() == "attached text"
    inner = [
        p
        for p in message.iter_attachments()
        if p.get_content_type() == "message/rfc822"
    ]
    assert inner[0].get_content()["Subject"] == "inner mail"
    images = [p for p in message.walk() if p.get_content_type() == "image/png"]
    assert [p["Content-ID"] for p in images] == ["<logo>"]


@pytest.mark.asyncio
async def test_new_body_gets_the_signature_by_default():
    service, drafts = _service(_reply_draft())
    await update_gmail_draft(
        service, USER, "r1", "m1", body="<p>新的</p>", body_format="html"
    )
    _, message = _sent(drafts)
    assert "My Signature" in _text(message, "plain")
    assert "<b>My Signature</b>" in _text(message, "html")


@pytest.mark.asyncio
async def test_empty_string_clears_recipients_and_none_keeps_them():
    service, drafts = _service(_reply_draft())
    await update_gmail_draft(service, USER, "r1", "m1", cc="", bcc="dave@example.com")
    _, message = _sent(drafts)
    assert message["Cc"] is None
    assert message["Bcc"] == "dave@example.com"
    assert message["To"] == "Alice <alice@example.com>"


@pytest.mark.asyncio
async def test_update_refuses_when_the_draft_was_saved_again():
    service, drafts = _service(_reply_draft(), message_id="m9")
    with pytest.raises(UserInputError, match="changed since it was read"):
        await update_gmail_draft(
            service, USER, "r1", expected_message_id="m1", body="x"
        )
    drafts.update.assert_not_called()


@pytest.mark.asyncio
async def test_update_without_any_field_is_rejected():
    service, drafts = _service(_reply_draft())
    with pytest.raises(UserInputError, match="Nothing to update"):
        await update_gmail_draft(service, USER, "r1", "m1")
    drafts.update.assert_not_called()


@pytest.mark.asyncio
async def test_delete_returns_the_content_it_removed():
    service, drafts = _service(_reply_draft())
    result = await delete_gmail_draft(
        service, USER, "r1", expected_message_id="m1", subject="Re: 報價單"
    )
    drafts.delete.assert_called_once_with(userId="me", id="r1")
    for expected in ("alice@example.com", "Re: 報價單", "舊的內文", "報價.pdf"):
        assert expected in result


@pytest.mark.asyncio
async def test_delete_refuses_when_the_draft_was_saved_again():
    service, drafts = _service(_reply_draft(), message_id="m9")
    with pytest.raises(UserInputError, match="changed since it was read"):
        await delete_gmail_draft(
            service, USER, "r1", expected_message_id="m1", subject="Re: 報價單"
        )
    drafts.delete.assert_not_called()


@pytest.mark.asyncio
async def test_no_draft_tool_ever_calls_send():
    service, drafts = _service(_reply_draft())
    await update_gmail_draft(service, USER, "r1", "m1", subject="x")
    await delete_gmail_draft(
        service, USER, "r1", expected_message_id="m1", subject="Re: 報價單"
    )
    drafts.send.assert_not_called()
    service.users().messages().send.assert_not_called()


@pytest.mark.asyncio
async def test_list_shows_the_ids_the_other_tools_need():
    service = Mock()
    drafts = service.users().drafts()
    drafts.list().execute.return_value = {
        "drafts": [{"id": "r1", "message": {"id": "m1"}}],
        "nextPageToken": "NEXT",
    }
    drafts.get().execute.return_value = {
        "id": "r1",
        "message": {
            "id": "m1",
            "threadId": "t1",
            "snippet": "hello",
            "payload": {
                "headers": [
                    {"name": "to", "value": "alice@example.com"},
                    {"name": "Subject", "value": "報價"},
                ]
            },
        },
    }
    result = await list_gmail_drafts(service, USER, query="報價", page_size=5)
    assert drafts.list.call_args.kwargs == {
        "userId": "me",
        "maxResults": 5,
        "q": "報價",
    }
    for expected in ("Draft ID: r1", "Message ID: m1", "alice@example.com", "NEXT"):
        assert expected in result


@pytest.mark.parametrize("tool", [update_gmail_draft, delete_gmail_draft])
def test_message_id_is_required(tool):
    parameter = inspect.signature(tool).parameters["expected_message_id"]
    assert parameter.default is inspect.Parameter.empty


@pytest.mark.asyncio
async def test_blank_message_id_does_not_bypass_the_check():
    service, drafts = _service(_reply_draft())
    with pytest.raises(UserInputError, match="changed since it was read"):
        await update_gmail_draft(service, USER, "r1", "", body="x")
    with pytest.raises(UserInputError, match="changed since it was read"):
        await delete_gmail_draft(service, USER, "r1", "", "Re: 報價單")
    drafts.update.assert_not_called()
    drafts.delete.assert_not_called()
