"""Updating a draft must not undo an edit made in Gmail, nor lose other fields.

Gmail gives a draft a new message ID on every save, so an update names the
version it was based on and is refused once that version is gone.
"""

from email.message import EmailMessage
from email.policy import SMTP

import pytest
from fastmcp.exceptions import ToolError

from tests.gmail.fake_mailbox import fake_gmail, parse_raw

PDF = b"%PDF-1.4 \x00\xff binary"
PATHS = [{"subject": "New"}, {"body": "New wording."}]


def _reply_draft() -> EmailMessage:
    """A reply with an unnamed inline image, two files and an attached email."""
    m = EmailMessage(policy=SMTP)
    m["From"] = "王小明 <user@example.com>"
    m["To"] = "Alice <alice@example.com>"
    m["Cc"] = "carol@example.com"
    m["Reply-To"] = "office@example.com"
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
    return m


async def _update(call_tool, service, **arguments):
    return await call_tool(
        service, "draft_gmail_message", action="update", draft_id="r1", **arguments
    )


def _written(service):
    return service.users().drafts().update.call_args.kwargs["body"]


@pytest.mark.asyncio
@pytest.mark.parametrize("change", PATHS)
@pytest.mark.parametrize(
    "version",
    [{}, {"expected_message_id": ""}, {"expected_message_id": " "}],
    ids=["omitted", "empty", "blank"],
)
async def test_update_must_name_the_version_it_read(call_tool, change, version):
    service = fake_gmail(draft=_reply_draft())
    with pytest.raises(ToolError, match="requires 'expected_message_id'"):
        await _update(call_tool, service, **change, **version)
    service.users().drafts().get.assert_not_called()
    service.users().drafts().update.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", PATHS)
async def test_update_is_refused_once_the_draft_was_saved_again(call_tool, change):
    service = fake_gmail(draft=_reply_draft(), draft_message_id="m9")
    with pytest.raises(ToolError, match="'m9'.*Nothing was done"):
        await _update(call_tool, service, expected_message_id="m1", **change)
    service.users().drafts().update.assert_not_called()
    # Seen right away, not after building a message around the newer version.
    service.users().threads().get.assert_not_called()
    service.users().drafts().get.assert_called_once()


@pytest.mark.asyncio
async def test_a_save_while_the_update_was_being_built_is_not_overwritten(call_tool):
    """Downloading attachments can take long enough for Gmail to autosave."""
    draft = EmailMessage(policy=SMTP)
    draft.set_content("old")
    draft.add_attachment(PDF, "application", "pdf", filename="報價.pdf")
    service = fake_gmail(draft=draft)
    read = service.users().drafts().get.side_effect

    def read_then_save(**kwargs):
        answer = read(**kwargs)
        service.users().drafts().get.side_effect = (
            fake_gmail(draft=draft, draft_message_id="m9").users().drafts().get
        )
        return answer

    service.users().drafts().get.side_effect = read_then_save
    with pytest.raises(ToolError, match="'m9'.*Nothing was done"):
        await _update(call_tool, service, expected_message_id="m1", body="New.")
    service.users().drafts().update.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", PATHS)
async def test_update_returns_the_version_it_wrote(call_tool, change):
    service = fake_gmail(draft=_reply_draft())
    result = await _update(call_tool, service, expected_message_id="m1", **change)
    assert "Draft ID: r1, Message ID: m2" in result


@pytest.mark.asyncio
async def test_create_returns_the_version_it_wrote(call_tool):
    service = fake_gmail(messages={"a": _reply_draft()})
    created = await call_tool(
        service, "draft_gmail_message", subject="Hi", body="B", to="a@example.com"
    )
    assert "Draft ID: r1, Message ID: m2" in created
    forwarded = await call_tool(service, "draft_gmail_message", forward_message_id="a")
    assert "Draft ID: r1, Message ID: m2" in forwarded


@pytest.mark.asyncio
async def test_a_new_subject_changes_nothing_else(call_tool):
    draft = _reply_draft()
    service = fake_gmail(draft=draft)
    await _update(call_tool, service, expected_message_id="m1", subject="Re: 修正")

    written = parse_raw(_written(service))
    before = {name: str(value) for name, value in draft.items()}
    after = {name: str(value) for name, value in written.items()}
    assert {name for name in before if before[name] != after[name]} == {"Subject"}
    assert after["Subject"] == "Re: 修正"
    assert _written(service)["message"]["threadId"] == "t1"
    assert "舊的內文" in written.get_body(("plain",)).get_content()


@pytest.mark.asyncio
async def test_a_new_body_keeps_everything_but_the_text(call_tool):
    draft = _reply_draft()
    service = fake_gmail(draft=draft)
    await _update(
        call_tool,
        service,
        expected_message_id="m1",
        body='<p>新的內文</p><img src="cid:logo">',
        body_format="html",
        include_signature=False,
    )

    written = parse_raw(_written(service))
    for part in ("plain", "html"):
        text = written.get_body((part,)).get_content()
        assert "新的內文" in text and "舊的內文" not in text
    for name in ("From", "To", "Cc", "Reply-To", "Subject", "In-Reply-To"):
        assert str(written[name]) == str(draft[name]), name
    # The reply chain may be folded differently.
    assert written["References"].split() == draft["References"].split()
    assert _written(service)["message"]["threadId"] == "t1"

    files = {p.get_filename(): p for p in written.iter_attachments()}
    assert files["報價.pdf"].get_content() == PDF
    assert files["notes.txt"].get_content().strip() == "attached text"
    (inner,) = [
        p
        for p in written.iter_attachments()
        if p.get_content_type() == "message/rfc822"
    ]
    assert inner.get_content()["Subject"] == "inner mail"
    (image,) = [p for p in written.walk() if p.get_content_type() == "image/png"]
    assert image["Content-ID"] == "<logo>"
    # Next to the HTML that shows it, not among the attachments.
    (related,) = [
        p for p in written.walk() if p.get_content_type() == "multipart/related"
    ]
    assert image in related.get_payload()


def _with_unnamed_image(m):
    m.add_alternative('<img src="cid:logo">', subtype="html")
    m.get_body(("html",)).add_related(b"\x89PNG", "image", "png", cid="<logo>")


def _with_attached_email(m):
    inner = EmailMessage(policy=SMTP)
    inner["Subject"] = "inner mail"
    inner.set_content("inner body")
    m.add_attachment(inner)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "add_part,content_type",
    [
        (_with_unnamed_image, "image/png"),
        (_with_attached_email, "message/rfc822"),
        (lambda m: m.add_attachment("unnamed note"), "text/plain"),
        (lambda m: m.add_attachment(PDF, "application", "pdf"), "application/pdf"),
    ],
    ids=["inline-image", "attached-email", "text", "pdf"],
)
async def test_a_part_without_a_file_name_survives_a_new_body(
    call_tool, add_part, content_type
):
    draft = EmailMessage(policy=SMTP)
    draft["Subject"] = "Hi"
    draft.set_content("old")
    add_part(draft)
    service = fake_gmail(draft=draft)
    await _update(call_tool, service, expected_message_id="m1", body="New wording.")

    written = parse_raw(_written(service))
    body_parts = {written.get_body(("plain",)), written.get_body(("html",))}
    (part,) = [
        p
        for p in written.walk()
        if not p.is_multipart() or p.get_content_type() == "message/rfc822"
        if p not in body_parts and p.get_content_type() == content_type
        if p.get_content_type() != "text/plain" or p.get_content_disposition()
    ]
    assert part.get_content_disposition() in ("attachment", "inline")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [{"clear_fields": ["attachments"]}, {"attachments": [{"content": "aGk="}]}],
)
async def test_dropping_the_attachments_still_drops_all_of_them(call_tool, change):
    service = fake_gmail(draft=_reply_draft())
    for attachment in change.get("attachments", []):
        attachment["filename"] = "new.txt"
    await _update(
        call_tool, service, expected_message_id="m1", body="New wording.", **change
    )
    written = parse_raw(_written(service))
    names = [p.get_filename() for p in written.iter_attachments()]
    assert names == (["new.txt"] if "attachments" in change else [])
    assert not [p for p in written.walk() if p.get_content_type() == "image/png"]
