"""A send may only go out if its arguments show everything in it.

The person approving a send sees the tool's arguments and nothing else.
Recipients taken from a thread, an inherited subject, a draft named by its ID, or
a forwarded message named by its ID would go out without anyone having seen them.
Each refusal says what the real value is, so the agent can ask again correctly.
"""

from email.message import EmailMessage
from email.policy import SMTP

import pytest
from fastmcp.exceptions import ToolError

from gmail import gmail_tools
from tests.gmail.fake_mailbox import fake_gmail, parse_raw

REPLY = {"thread_id": "t1", "body": "ok"}
QUOTE = {
    **REPLY,
    "to": "vendor@example.com",
    "subject": "Re: Q3",
    "quote_original": True,
}
FORWARD = {
    "forward_message_id": "a",
    "to": "a@example.com",
    "subject": "Fwd: 週報",
}


def _mail(subject="Q3 合約", files=("合約.pdf",), message_id="<p@x>"):
    message = EmailMessage(policy=SMTP)
    message["From"] = "vendor@example.com"
    message["To"] = "user@example.com, boss@example.com"
    message["Cc"] = "stranger@evil.example"
    message["Date"] = "Mon, 1 Jun 2026 10:00:00 +0000"
    message["Message-ID"] = message_id
    if subject is not None:
        message["Subject"] = subject
    message.set_content("secret")
    for name in files:
        message.add_attachment(b"pdf", "application", "pdf", filename=name)
    return message


@pytest.fixture
def send(call_tool):
    """Call send_gmail_message and return the message sent, or raise."""

    async def call(_mailbox=None, **arguments):
        service = fake_gmail(
            messages=_mailbox or {"a": _mail()}, draft=_mail("草稿主旨")
        )
        sent = service.users().messages().send
        arguments = {"include_signature": False, **arguments}
        try:
            await call_tool(service, "send_gmail_message", **arguments)
        except ToolError:
            sent.assert_not_called()
            service.users().drafts().send.assert_not_called()
            raise
        sent.assert_called_once()
        return parse_raw(sent.call_args.kwargs["body"])

    return call


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "recipients", [{}, {"to": "vendor@example.com", "subject": "Re: Q3 合約"}]
)
async def test_reply_all_is_refused_even_with_recipients(send, recipients):
    with pytest.raises(ToolError, match="Nothing was sent. reply_all"):
        await send(**REPLY, reply_all=True, **recipients)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [{"body": "ok"}, REPLY, {"forward_message_id": "a"}])
@pytest.mark.parametrize("blank", [{}, {"missing": ""}, {"missing": "  "}])
@pytest.mark.parametrize("missing", ["to", "subject"])
async def test_recipient_and_subject_must_be_given(send, mode, blank, missing):
    given = {"to": "a@example.com", "subject": "Hi", "original_subject": "Q3 合約"}
    del given[missing]
    given |= {missing: value for value in blank.values()}
    with pytest.raises(ToolError, match=f"Nothing was sent. Pass '{missing}'"):
        await send(**mode, **given, original_attachments=["合約.pdf"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "extra", [{}, {"to": "a@example.com", "subject": "Hi", "body": "harmless"}]
)
async def test_a_draft_cannot_be_sent_by_its_id(send, extra):
    with pytest.raises(ToolError, match="Nothing was sent. draft_id"):
        await send(draft_id="r1", **extra)


# --- forwards ---


@pytest.mark.asyncio
@pytest.mark.parametrize("shown", [{}, {"original_subject": "週報"}])
async def test_forward_must_name_the_message(send, shown):
    with pytest.raises(ToolError, match="Nothing was sent.*'Q3 合約'"):
        await send(**FORWARD, **shown, original_attachments=["合約.pdf"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "shown", [None, [], ["x.pdf"], ["合約.pdf", "x.pdf"], ["合約.pdf", "合約.pdf"]]
)
async def test_forward_must_name_exactly_the_attachments(send, shown):
    with pytest.raises(ToolError, match=r"Nothing was sent.*\['合約.pdf'\]"):
        await send(**FORWARD, original_subject="Q3 合約", original_attachments=shown)


@pytest.mark.asyncio
async def test_visible_forward_goes_out(send):
    message = await send(
        **FORWARD, original_subject="Q3  合約", original_attachments=["合約.pdf"]
    )
    assert message["To"] == "a@example.com" and message["Cc"] is None
    assert message["Subject"] == "Fwd: 週報"
    assert [p.get_filename() for p in message.iter_attachments()] == ["合約.pdf"]


@pytest.mark.asyncio
async def test_forward_without_attachments_need_not_name_them(send):
    message = await send(
        **FORWARD, original_subject="Q3 合約", include_forwarded_attachments=False
    )
    assert not list(message.iter_attachments())


@pytest.mark.asyncio
async def test_a_message_without_a_subject_is_named_by_an_empty_one(send):
    mailbox = {"a": _mail(subject=None, files=())}
    with pytest.raises(ToolError, match="Nothing was sent"):
        await send(mailbox, **FORWARD)
    await send(mailbox, **FORWARD, original_subject="")


# --- quoted replies ---


@pytest.mark.asyncio
@pytest.mark.parametrize("shown", [{}, {"original_subject": "週報"}])
async def test_quoting_must_name_the_message(send, shown):
    with pytest.raises(ToolError, match="Nothing was sent.*'Q3 合約'"):
        await send(**QUOTE, **shown)


@pytest.mark.asyncio
async def test_the_subject_checked_is_that_of_the_message_quoted(send):
    """A thread can change its subject; the quote is its latest message, or the
    one in_reply_to names, not the one that started it."""
    mailbox = {
        "a": _mail("開頭", message_id="<first@x>"),
        "b": _mail("薪資表", message_id="<last@x>"),
    }
    with pytest.raises(ToolError, match="Nothing was sent.*'薪資表'"):
        await send(mailbox, **QUOTE, original_subject="開頭")
    with pytest.raises(ToolError, match="Nothing was sent.*'開頭'"):
        await send(mailbox, **QUOTE, original_subject="薪資表", in_reply_to="<first@x>")


@pytest.mark.asyncio
async def test_a_quote_that_cannot_be_checked_is_not_sent(send):
    with pytest.raises(ToolError, match="Nothing was sent. The message to quote"):
        await send(**QUOTE, original_subject="Q3 合約", in_reply_to="<other@x>")


@pytest.mark.asyncio
async def test_visible_reply_goes_to_exactly_the_shown_recipients(send):
    message = await send(**QUOTE, original_subject="Q3 合約")
    assert message["To"] == "vendor@example.com"
    assert message["Cc"] is None and message["Bcc"] is None
    assert message["In-Reply-To"] == "<p@x>"
    assert "secret" in message.get_body(("plain",)).get_content()


# --- attachments given as links to this server ---


@pytest.fixture
def stored_file(monkeypatch, tmp_path):
    path = tmp_path / "file"
    path.write_bytes(b"data")
    metadata = {"filename": "薪資表.xlsx", "mime_type": "application/octet-stream"}
    monkeypatch.setattr(
        gmail_tools, "resolve_local_attachment", lambda url: (path, metadata)
    )
    return "http://localhost:8000/attachments/3f2a"


@pytest.mark.asyncio
@pytest.mark.parametrize("name", [{}, {"filename": "菜單.xlsx"}])
async def test_a_file_behind_an_opaque_link_must_be_named(send, stored_file, name):
    with pytest.raises(ToolError, match="Nothing was sent.*薪資表.xlsx"):
        await send(
            to="a@example.com",
            subject="Hi",
            body="ok",
            attachments=[{"url": stored_file, **name}],
        )


@pytest.mark.asyncio
async def test_a_named_file_behind_a_link_goes_out(send, stored_file):
    message = await send(
        to="a@example.com",
        subject="Hi",
        body="ok",
        attachments=[{"url": stored_file, "filename": "薪資表.xlsx"}],
    )
    assert [p.get_filename() for p in message.iter_attachments()] == ["薪資表.xlsx"]
