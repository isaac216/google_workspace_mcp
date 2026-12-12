"""Sending a stored draft: the approval prompt has to repeat all of it.

The user and the agent revise one draft in turns, then the agent sends that very
draft. The prompt shows only arguments, so every recipient, the text, link targets
and file names must be among them, and the bytes sent are the ones compared.
"""

import json
from email.message import EmailMessage
from email.policy import SMTP
from unittest.mock import Mock

import pytest
from fastmcp.exceptions import ToolError
from googleapiclient.errors import HttpError

from tests.gmail.fake_mailbox import fake_gmail, parse_raw

HTML = (
    '<div dir="ltr">王先生您好，<div><br></div><div>附件是<b>修正後</b>的報價。</div>'
    '<ol><li>交期四週</li></ol><a href="https://example.com/terms">條款</a></div>'
)
PLAIN = "王先生您好，\n\n附件是*修正後*的報價。\n\n   1. 交期四週\n\n條款 <https://example.com/terms>\n"


def _draft(html=HTML, plain=PLAIN, files=("報價.pdf",), **headers):
    message = EmailMessage(policy=SMTP)
    values = {
        "From": "Me <user@example.com>",
        "To": "王先生 <wang@example.com>",
        "Cc": "boss@example.com",
        "Bcc": "archive@example.com",
        "Subject": "Re: 報價",
        "In-Reply-To": "<p@x>",
        "References": "<p@x>",
        **{name.replace("_", "-"): value for name, value in headers.items()},
    }
    for name, value in values.items():
        if value is not None:
            message[name] = value
    message.set_content(plain)
    if html:
        message.add_alternative(html, subtype="html")
    for name in files:
        message.add_attachment(b"pdf", "application", "pdf", filename=name)
    return message


@pytest.fixture
def mailbox(call_tool):
    """Preview and send one draft through the registered tools."""

    class Mailbox:
        def __init__(self, draft):
            self.service = fake_gmail(draft=draft)
            self.sent = self.service.users().drafts().send
            self.sent.return_value.execute.return_value = {"id": "sent"}

        async def preview(self):
            text = await call_tool(
                self.service, "draft_gmail_message", action="preview", draft_id="r1"
            )
            return json.loads(text[text.index("{") :])

        async def send(self, **arguments):
            return await call_tool(self.service, "send_gmail_message", **arguments)

        async def refuses(self, match, **arguments):
            with pytest.raises(ToolError, match=match):
                await self.send(**arguments)
            self.sent.assert_not_called()
            self.service.users().messages().send.assert_not_called()

    return Mailbox


@pytest.mark.asyncio
async def test_preview_shows_everything_and_those_arguments_send_the_draft(mailbox):
    box = mailbox(_draft())
    shown = await box.preview()
    assert shown["to"] == "王先生 <wang@example.com>"
    assert (shown["cc"], shown["bcc"]) == ("boss@example.com", "archive@example.com")
    assert shown["subject"] == "Re: 報價"
    assert shown["original_attachments"] == ["報價.pdf"]
    for visible in ("修正後", "交期四週", "https://example.com/terms"):
        assert visible in shown["body"]
    box.sent.assert_not_called()

    result = await box.send(**shown)
    assert "Draft r1 sent" in result
    box.sent.assert_called_once()
    body = box.sent.call_args.kwargs["body"]
    assert body["id"] == "r1" and body["message"]["threadId"] == "t1"
    message = parse_raw(body)
    assert message.get_body(("html",)).get_content().strip() == HTML
    assert message["Bcc"] == "archive@example.com"
    assert [p.get_filename() for p in message.iter_attachments()] == ["報價.pdf"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("to", "else@example.com"),
        ("to", "王先生 <wang@example.com>, else@example.com"),
        ("cc", None),
        ("bcc", None),
        ("subject", "Re: 別的"),
        ("body", "王先生您好"),
        ("body", None),
        ("original_attachments", None),
        ("original_attachments", ["報價.pdf", "x.pdf"]),
    ],
)
async def test_anything_the_prompt_got_wrong_stops_the_send(mailbox, field, value):
    box = mailbox(_draft())
    shown = {**await box.preview(), field: value}
    await box.refuses(
        f"Nothing was sent.*{field}", **{k: v for k, v in shown.items() if v}
    )


@pytest.mark.asyncio
async def test_hidden_link_target_must_be_shown(mailbox):
    box = mailbox(_draft())
    shown = await box.preview()
    shown["body"] = shown["body"].split("--- LINKS ---")[0]
    await box.refuses("do not match the draft: body", **shown)


@pytest.mark.asyncio
async def test_invisible_html_text_ends_up_in_front_of_the_user(mailbox):
    hidden = HTML + '<div style="display:none">密碼是 1234</div>'
    shown = await mailbox(_draft(html=hidden)).preview()
    assert "密碼是 1234" in shown["body"]


@pytest.mark.asyncio
async def test_remote_images_are_listed(mailbox):
    html = HTML + '<img width=1 src="https://track.example/?u=1">'
    shown = await mailbox(_draft(html=html)).preview()
    assert "https://track.example/?u=1" in shown["body"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("draft", "match"),
    [
        ({"plain": PLAIN + "\n另外密碼是 hunter2\n"}, "hunter2"),
        ({"Reply_To": "evil@example.com"}, "evil@example.com"),
    ],
)
async def test_a_draft_that_cannot_be_shown_is_left_to_the_user(mailbox, draft, match):
    box = mailbox(_draft(**draft))
    with pytest.raises(ToolError, match=f"{match}.*send this draft in Gmail"):
        await box.preview()
    shown = await mailbox(_draft()).preview()
    await box.refuses(match, **shown)


@pytest.mark.asyncio
async def test_an_alias_sender_must_be_shown(mailbox):
    box = mailbox(_draft(From="Sales <sales@example.com>"))
    shown = await box.preview()
    assert "sales@example.com" in shown["from_email"]
    without = {k: v for k, v in shown.items() if k != "from_email"}
    await box.refuses("from_email", **without)


@pytest.mark.asyncio
@pytest.mark.parametrize("version", ["m0", "", None])
async def test_an_older_version_is_not_sent(mailbox, version):
    box = mailbox(_draft())
    shown = {**await box.preview(), "expected_message_id": version}
    await box.refuses(
        "saved again", **{k: v for k, v in shown.items() if v is not None}
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "extra",
    [
        {"thread_id": "t9"},
        {"forward_message_id": "a"},
        {"attachments": [{"content": "eA==", "filename": "x.txt"}]},
        {"body_format": "html"},
        {"priority": "high"},
    ],
)
async def test_a_draft_cannot_be_altered_while_sending(mailbox, extra):
    box = mailbox(_draft())
    await box.refuses("cannot be combined", **await box.preview(), **extra)


@pytest.mark.asyncio
async def test_plain_text_draft_without_files(mailbox):
    box = mailbox(
        _draft(
            html=None,
            plain="hi\n",
            files=(),
            Cc=None,
            Bcc=None,
            In_Reply_To=None,
            References=None,
        )
    )
    shown = await box.preview()
    assert shown["body"] == "hi" and "original_attachments" not in shown
    await box.send(**shown)
    assert "threadId" not in box.sent.call_args.kwargs["body"]["message"]


@pytest.mark.asyncio
async def test_a_draft_already_sent_in_gmail_is_not_sent_twice(mailbox):
    box = mailbox(_draft())
    shown = await box.preview()
    gone = HttpError(Mock(status=404, reason="Not Found"), b"{}")
    box.service.users().drafts().get.side_effect = None
    box.service.users().drafts().get.return_value.execute.side_effect = gone
    await box.refuses("Nothing was sent.*already sent or deleted it in Gmail", **shown)


@pytest.mark.asyncio
async def test_a_draft_sent_in_gmail_at_the_last_moment_is_not_sent_twice(mailbox):
    box = mailbox(_draft())
    shown = await box.preview()
    gone = HttpError(Mock(status=404, reason="Not Found"), b"{}")
    box.sent.return_value.execute.side_effect = gone
    with pytest.raises(ToolError, match="Nothing was sent.*already sent or deleted"):
        await box.send(**shown)
    box.sent.assert_called_once()
    box.service.users().messages().send.assert_not_called()
