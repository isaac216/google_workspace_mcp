"""Sending and deleting mail must ask a person on each call.

Claude Code honours _meta["anthropic/requiresUserInteraction"] in every
permission mode, including bypassPermissions, and ignores any value other than
the JSON boolean true. Email bodies are written by outsiders, so an instruction
hidden in one must never send or delete mail without someone agreeing to it.
The prompt shows the tool's arguments, so deletions carry the subject too.
"""

import ast
from email.message import EmailMessage
from email.policy import SMTP
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from googleapiclient.errors import HttpError
from httplib2 import Response

from auth.scopes import GMAIL_SEND_SCOPE
from core.server import server
from gmail import gmail_tools
from tests.gmail.fake_mailbox import fake_gmail

FLAG = "anthropic/requiresUserInteraction"
ASKS = {"send_gmail_message", "delete_gmail_draft", "trash_gmail_messages"}
PDF = b"%PDF-1.4"


async def _listed_tools():
    async with Client(server) as client:
        return {tool.name: tool for tool in await client.list_tools()}


@pytest.mark.asyncio
async def test_exactly_the_sending_and_deleting_tools_ask():
    asking = {
        name
        for name, tool in (await _listed_tools()).items()
        if (tool.meta or {}).get(FLAG) is True
    }
    assert asking == ASKS


def test_every_tool_holding_the_send_scope_asks():
    for name in dir(gmail_tools):
        tool = getattr(gmail_tools, name)
        fn = getattr(tool, "fn", tool)
        if GMAIL_SEND_SCOPE in getattr(fn, "_required_google_scopes", []):
            assert name in ASKS


# Every place in gmail/ that can send, delete or relabel mail, and the tools it
# serves. A new entry, say from an upstream release, needs a look at whether the
# tool reaching it asks, and whether its arguments show what will happen.
REVIEWED_CALLS = {
    ("send_gmail_message", "messages.send"),
    ("_forward_gmail_message_impl", "messages.send"),  # sends for the tool above only
    ("send_stored_draft", "drafts.send"),  # sends for send_gmail_message only
    ("delete_gmail_draft", "drafts.delete"),
    ("_move_message", "messages.trash"),  # trash_gmail_messages
    ("_move_message", "messages.modify"),  # trash_gmail_messages
    # These refuse to add TRASH and SPAM.
    ("modify_gmail_message_labels", "messages.modify"),
    ("batch_modify_gmail_message_labels", "messages.batchModify"),
    ("modify_gmail_thread_labels", "threads.modify"),
    # manage_gmail_filter(action="apply"), offered at gmail:full only.
    ("apply_gmail_filter_to_existing", "messages.batchModify"),
}
WATCHED = {
    "messages": {
        "send",
        "trash",
        "delete",
        "batchDelete",
        "modify",
        "batchModify",
        "insert",
        "import_",
    },
    "threads": {"trash", "delete", "modify"},
    "drafts": {"send", "delete"},
}


def _calls_that_send_or_delete():
    for path in Path(gmail_tools.__file__).parent.glob("*.py"):
        for function in ast.parse(path.read_text()).body:
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(function):
                # service.users().<resource>().<method>(...)
                match node:
                    case ast.Attribute(
                        value=ast.Call(func=ast.Attribute(attr=resource)), attr=method
                    ) if method in WATCHED.get(resource, ()):
                        yield function.name, f"{resource}.{method}"


def test_no_other_code_path_sends_or_deletes():
    assert set(_calls_that_send_or_delete()) == REVIEWED_CALLS


def test_only_the_send_tool_sends_stored_drafts():
    tree = ast.parse(Path(gmail_tools.__file__).read_text())
    callers = {
        function.name
        for function in tree.body
        if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef))
        for node in ast.walk(function)
        if isinstance(node, ast.Name) and node.id == "send_stored_draft"
    }
    assert callers == {"send_gmail_message"}


# --- the draft tool, which does not ask ---


@pytest.mark.asyncio
async def test_the_draft_tool_can_neither_delete_nor_send(call_tool):
    service = fake_gmail(draft=_mail("合約"))
    for action in ("delete", "send"):
        with pytest.raises(ToolError, match="'create', 'update', 'list' or 'preview'"):
            await call_tool(
                service, "draft_gmail_message", action=action, draft_id="r1"
            )
    service.users().drafts().delete.assert_not_called()
    service.users().drafts().send.assert_not_called()


# --- delete_gmail_draft ---


def _mail(subject, text="內文"):
    message = EmailMessage(policy=SMTP)
    message["To"] = "alice@example.com"
    message["Cc"] = "carol@example.com"
    if subject is not None:
        message["Subject"] = subject
    message.set_content(text)
    message.add_attachment(PDF, "application", "pdf", filename="報價.pdf")
    return message


@pytest.mark.asyncio
async def test_delete_draft_returns_the_content_it_removed(call_tool):
    service = fake_gmail(draft=_mail("Re: 報價單"))
    result = await call_tool(
        service,
        "delete_gmail_draft",
        draft_id="r1",
        expected_message_id="m1",
        subject="Re:  報價單",
    )
    service.users().drafts().delete.assert_called_once_with(userId="me", id="r1")
    for expected in ("alice@", "carol@", "Re: 報價單", "內文", "報價.pdf"):
        assert expected in result


@pytest.mark.asyncio
@pytest.mark.parametrize("shown", ["測試草稿", ""])
async def test_draft_is_kept_when_the_subject_shown_was_wrong(call_tool, shown):
    service = fake_gmail(draft=_mail("合約回覆"))
    with pytest.raises(ToolError, match="合約回覆"):
        await call_tool(
            service,
            "delete_gmail_draft",
            draft_id="r1",
            expected_message_id="m1",
            subject=shown,
        )
    service.users().drafts().delete.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("version", ["m1", "", " "])
async def test_draft_is_kept_when_it_was_saved_again(call_tool, version):
    service = fake_gmail(draft=_mail("合約"), draft_message_id="m9")
    with pytest.raises(ToolError, match="'m9'"):
        await call_tool(
            service,
            "delete_gmail_draft",
            draft_id="r1",
            expected_message_id=version,
            subject="合約",
        )
    service.users().drafts().delete.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["expected_message_id", "subject"])
async def test_delete_draft_requires_what_the_prompt_shows(call_tool, missing):
    service = fake_gmail(draft=_mail("合約"))
    arguments = {"draft_id": "r1", "expected_message_id": "m1", "subject": "合約"}
    del arguments[missing]
    with pytest.raises(ToolError, match=missing):
        await call_tool(service, "delete_gmail_draft", **arguments)
    service.users().drafts().delete.assert_not_called()


@pytest.mark.asyncio
async def test_deleting_a_draft_that_is_gone_says_how_to_find_the_live_ones(call_tool):
    service = fake_gmail(draft=_mail("合約"))
    get = service.users().drafts().get
    get.side_effect = None
    get.return_value.execute.side_effect = HttpError(Response({"status": 404}), b"{}")
    with pytest.raises(ToolError, match="action='list'"):
        await call_tool(
            service,
            "delete_gmail_draft",
            draft_id="r1",
            expected_message_id="m1",
            subject="合約",
        )


# --- trash_gmail_messages ---


@pytest.mark.asyncio
async def test_trash_moves_the_messages_and_never_deletes(call_tool):
    service = fake_gmail(messages={"a": _mail("週報  12/12"), "b": _mail(None)})
    result = await call_tool(
        service, "trash_gmail_messages", messages={"a": "週報 12/12", "b": ""}
    )
    api = service.users().messages()
    assert [c.kwargs["id"] for c in api.trash.call_args_list] == ["a", "b"]
    api.delete.assert_not_called()
    api.batchDelete.assert_not_called()
    assert "週報" in result


@pytest.mark.asyncio
async def test_spam_is_a_label_change(call_tool):
    service = fake_gmail(messages={"a": _mail("中獎通知")})
    await call_tool(
        service,
        "trash_gmail_messages",
        messages={"a": "中獎通知"},
        destination="spam",
    )
    api = service.users().messages()
    assert api.modify.call_args.kwargs["body"]["addLabelIds"] == ["SPAM"]
    api.trash.assert_not_called()


@pytest.mark.asyncio
async def test_one_wrong_subject_moves_nothing(call_tool):
    service = fake_gmail(messages={"a": _mail("廣告"), "b": _mail("合約正本")})
    with pytest.raises(ToolError, match="合約正本"):
        await call_tool(
            service, "trash_gmail_messages", messages={"a": "廣告", "b": "廣告"}
        )
    service.users().messages().trash.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [0, 51])
async def test_one_approval_covers_at_most_fifty_messages(call_tool, count):
    ids = [str(i) for i in range(count)]
    service = fake_gmail(messages={i: _mail("x") for i in ids})
    with pytest.raises(ToolError, match="between 1 and 50"):
        await call_tool(
            service, "trash_gmail_messages", messages=dict.fromkeys(ids, "x")
        )
    service.users().messages().trash.assert_not_called()


@pytest.mark.asyncio
async def test_a_failure_part_way_says_what_was_moved(call_tool):
    service = fake_gmail(messages={i: _mail(f"mail {i}") for i in "abc"})
    trash = service.users().messages().trash
    failing = HttpError(Response({"status": 500}), b"{}")
    trash.return_value.execute.side_effect = [{}, failing, {}]
    with pytest.raises(ToolError) as error:
        await call_tool(
            service, "trash_gmail_messages", messages={i: f"mail {i}" for i in "abc"}
        )
    moved, _, not_moved = str(error.value).partition("Not moved")
    assert "mail a" in moved and "mail c" in moved
    assert "mail b" in not_moved


# --- the labelling tools, which do not ask ---


@pytest.mark.asyncio
@pytest.mark.parametrize("label", ["TRASH", "SPAM", "trash", " SPAM "])
@pytest.mark.parametrize(
    "tool,target",
    [
        ("modify_gmail_message_labels", {"message_id": "a"}),
        ("batch_modify_gmail_message_labels", {"message_ids": ["a"]}),
        ("batch_modify_gmail_message_labels", {"thread_ids": ["t1"]}),
    ],
    ids=["message", "batch", "thread"],
)
async def test_labelling_tools_cannot_delete(call_tool, tool, target, label):
    service = fake_gmail(messages={"a": _mail("合約")})
    service.users.reset_mock()
    with pytest.raises(ToolError, match="trash_gmail_messages"):
        await call_tool(service, tool, **target, add_label_ids=["STARRED", label])
    service.users.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("label", ["TRASH", "SPAM"])
async def test_taking_mail_out_of_trash_or_spam_is_allowed(call_tool, label):
    service = fake_gmail(messages={"a": _mail("合約")})
    change = {"add_label_ids": ["INBOX"], "remove_label_ids": [label]}
    body = {"addLabelIds": ["INBOX"], "removeLabelIds": [label]}

    await call_tool(service, "modify_gmail_message_labels", message_id="a", **change)
    assert service.users().messages().modify.call_args.kwargs["body"] == body

    await call_tool(
        service, "batch_modify_gmail_message_labels", thread_ids=["t1"], **change
    )
    assert service.users().threads().modify.call_args.kwargs["body"] == body
