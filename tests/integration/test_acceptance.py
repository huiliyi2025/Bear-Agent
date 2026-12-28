"""Exercise programmable checks through the same runtime as real plans."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError
from tests.support import make_container, new_session, text_script, tool_script

from bear_agent.core.errors import PlanValidationError
from bear_agent.core.events import EventType
from bear_agent.tasks.checks import evaluate_checks
from bear_agent.tasks.models import AcceptanceCheck, PlanDraft, TaskSpec


def _complete(key: str) -> list:
    return [
        tool_script(
            key, "task_complete", {"summary": "Everything passed", "evidence": ["claimed"]}
        ),
        text_script("done"),
    ]


def _draft(*checks: dict, mode: str = "evidence") -> PlanDraft:
    return PlanDraft(
        goal="produce a result",
        tasks=[
            TaskSpec(
                key="T1",
                title="Produce",
                description="Write a result",
                checks=list(checks),
                max_attempts=2,
                verification=mode,
            )
        ],
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"kind": "file_contains", "path": "a", "value": ""},
        {"kind": "json_equals", "path": "a", "value": "{"},
        {"kind": "file_exists", "command": "echo hello"},
        {"kind": "command_success", "command": " "},
        {"kind": "file_exists", "path": "a", "extra": True},
        {"kind": "execute", "command": "echo hello"},
    ],
)
def test_invalid_check_rejected(bad: dict) -> None:
    with pytest.raises(ValidationError):
        AcceptanceCheck.model_validate(bad)


async def test_repair_uses_feedback_and_rechecks_before_model(workspace: Path, settings) -> None:
    scripts = [
        tool_script("bad", "write_file", {"path": "out.json", "content": "{"}),
        *_complete("first"),
        tool_script("good", "write_file", {"path": "out.json", "content": '{"n": 2, "a": true}'}),
        *_complete("second"),
        text_script('{"completed":true,"reason":"correct","unmet":[]}'),
    ]
    container, provider = make_container(settings, workspace, scripts)
    try:
        session = await new_session(container, workspace)
        draft = _draft(
            {"kind": "file_exists", "path": "out.json"},
            {"kind": "file_written", "path": "out.json"},
            {"kind": "file_contains", "path": "out.json", "value": '"n"'},
            {"kind": "json_equals", "path": "out.json", "value": '{"a":true,"n":2}'},
            mode="model",
        )
        await container.tasks.create_plan(session.id, draft)
        report = await container.runtime.run_plan(session.id)
        assert report.status == "completed"
        task = (await container.tasks.list_tasks(session.id))[0]
        first, last = await container.tasks.attempts(task.id)
        assert first.verification["source"] == "checks"
        assert "invalid JSON" in first.error_message
        assert last.verification["source"] == "model"
        assert all(row["passed"] for row in last.verification["checks"])
        prompt = provider.requests[3].messages[-1].text_content()
        assert "Repair the previous attempt" in prompt and "invalid JSON" in prompt
        assert len(provider.requests) == 7
        assert (await container.audit.verify()).ok
        draft.tasks[0].checks = [AcceptanceCheck(kind="file_exists", path="another.json")]
        await container.tasks.revise_plan(session.id, draft, reason="new artifact")
        revised = await container.tasks.get_task(task.id)
        assert revised.status == "pending" and revised.attempt_count == 0
        assert revised.metadata["checks"][0]["path"] == "another.json"
    finally:
        await container.close()


async def test_old_file_or_claim_cannot_substitute_for_current_write(
    workspace: Path, settings
) -> None:
    settings.tasks.verify_completion = False
    container, _ = make_container(
        settings,
        workspace,
        [
            tool_script("w", "write_file", {"path": "out.txt", "content": "wrong"}),
            *_complete("first"),
            *_complete("second"),
        ],
    )
    try:
        session = await new_session(container, workspace)
        await container.tasks.create_plan(
            session.id,
            _draft(
                {"kind": "file_written", "path": "out.txt"},
                {"kind": "file_equals", "path": "out.txt", "value": "correct"},
                mode="model",
            ),
        )
        report = await container.runtime.run_plan(session.id)
        assert report.status == "failed"
        task = (await container.tasks.list_tasks(session.id))[0]
        first, second = await container.tasks.attempts(task.id)
        assert first.verification["checks"][0]["passed"]
        assert not second.verification["checks"][0]["passed"]
        assert second.status == "failed"
    finally:
        await container.close()


@pytest.mark.parametrize("path", ["../outside.txt", ".env", ".git/config", "C:\\other\\file"])
async def test_restricted_paths_block_without_retry(workspace: Path, settings, path: str) -> None:
    container, _ = make_container(settings, workspace, _complete("first"))
    try:
        session = await new_session(container, workspace)
        await container.tasks.create_plan(session.id, _draft({"kind": "file_exists", "path": path}))
        assert (await container.runtime.run_plan(session.id)).status == "blocked"
        task = (await container.tasks.list_tasks(session.id))[0]
        assert task.attempt_count == 1
        assert "verification unavailable" in task.last_error
    finally:
        await container.close()


async def test_command_checks_read_only_current_run_and_latest_exit_status(
    workspace: Path, settings
) -> None:
    container, _ = make_container(settings, workspace, [])
    try:
        session = await new_session(container, workspace)
        spec = {"kind": "command_success", "command": "python -m pytest"}
        await container.tasks.create_plan(session.id, _draft(spec))
        _, attempt = await container.tasks.claim_next(session.id, run_id="current")

        async def passed() -> bool:
            return (await evaluate_checks([spec], container.path_guard, container.db, attempt))[0][
                "passed"
            ]

        async def record(key: str, run: str, code: int) -> None:
            await container.sessions.tool_calls.start(
                session.id, key, key, "bash", {"command": spec["command"]}, False
            )
            await container.sessions.tool_calls.finish(key, "completed" if not code else "failed")
            await container.recorder.record(
                session.id,
                EventType.TOOL_CALL_COMPLETED if not code else EventType.TOOL_CALL_FAILED,
                run_id=run,
                turn_id=key,
                payload={"tool_call_id": key, "name": "bash", "exit_code": code},
            )

        assert not await passed()
        await record("old", "other", 0)
        assert not await passed()
        await record("run1", "current", 0)
        assert await passed()
        await record("run2", "current", 1)
        assert not await passed()
        assert len(await container.sessions.tool_calls_for(session.id)) == 3
    finally:
        await container.close()


async def test_checks_do_not_store_registered_secrets(workspace: Path, settings) -> None:
    container, _ = make_container(settings, workspace, [])
    try:
        session = await new_session(container, workspace)
        container.redactor.register("fake", "sensitive-marker")
        with pytest.raises(PlanValidationError, match="secrets"):
            await container.tasks.create_plan(
                session.id,
                _draft({"kind": "file_contains", "path": "a", "value": "sensitive-marker"}),
            )
        assert await container.tasks.get_plan(session.id) is None
    finally:
        await container.close()
