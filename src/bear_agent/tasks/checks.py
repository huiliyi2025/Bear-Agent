"""Read-only task acceptance checks against workspace state and recorded tool results."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path, PureWindowsPath
from typing import Any

from bear_agent.policy.path_guard import PathAccessError, PathGuard
from bear_agent.storage.database import Database
from bear_agent.tasks.models import AcceptanceCheck, TaskAttemptRecord
from bear_agent.tools.builtin.files import MAX_READ_BYTES


async def _tool_results(db: Database, attempt: TaskAttemptRecord) -> list[dict[str, Any]]:
    # Match the run, session, turn and call. Provider call IDs can repeat between turns.
    if not attempt.run_id:
        return []
    rows = await db.run(
        lambda conn: conn.execute(
            """
        SELECT e.payload_json, t.name, t.status,
               CASE WHEN t.name='bash' THEN json_extract(t.args_json, '$.command') END AS command
          FROM events e JOIN tool_calls t
            ON t.session_id=e.session_id AND t.turn_id=e.turn_id
           AND t.id=json_extract(e.payload_json, '$.tool_call_id')
         WHERE e.session_id=? AND e.run_id=?
           AND e.type IN ('tool.call.completed', 'tool.call.failed')
           AND t.name IN ('write_file','edit_file','bash')
         ORDER BY e.seq DESC
        """,
            (attempt.session_id, attempt.run_id),
        ).fetchall()
    )
    return [dict(row, payload=json.loads(row["payload_json"])) for row in rows]


def _canonical_json(text: str) -> str:
    # Object key order and whitespace don't matter. Keep booleans distinct from numbers.
    return json.dumps(json.loads(text), sort_keys=True, allow_nan=False)


def _failure(check: AcceptanceCheck, guard: PathGuard, results: list[dict[str, Any]]) -> str:
    if check.kind == "command_success":
        for row in results:
            if row["name"] == "bash" and row["command"] == check.command:
                payload = row["payload"]
                if (
                    row["status"] == "completed"
                    and payload.get("exit_code") == 0
                    and not payload.get("is_error")
                ):
                    return ""
                return "latest matching command did not succeed"
        return "no matching command recorded in this attempt"

    raw = check.path or ""
    if PureWindowsPath(raw).anchor or ".." in PureWindowsPath(raw).parts or ":" in raw:
        raise PathAccessError("expected a workspace-relative path")
    path = guard.resolve(raw, mode="read")
    if not path.is_relative_to(guard.cwd) or ".git" in {
        part.lower() for part in path.relative_to(guard.cwd).parts
    }:
        raise PathAccessError("restricted workspace path")
    if not path.is_file():
        return "regular file missing"
    if check.kind == "file_exists":
        return ""
    if check.kind == "file_written":
        relative = path.relative_to(guard.cwd)
        if any(
            row["name"] in {"write_file", "edit_file"}
            and row["status"] == "completed"
            and not row["payload"].get("is_error")
            and any(Path(item) == relative for item in row["payload"].get("files_changed", []))
            for row in results
        ):
            return ""
        return "no successful file write in this attempt"

    with path.open("rb") as source:
        data = source.read(MAX_READ_BYTES + 1)
    if len(data) > MAX_READ_BYTES:
        return "file exceeds the read limit"
    try:
        text = data.decode("utf-8").replace("\r\n", "\n")
    except UnicodeDecodeError:
        return "file is not UTF-8"
    expected = check.value or ""
    if check.kind == "file_contains":
        return "" if expected in text else "required text missing"
    if check.kind == "file_equals":
        return "" if expected == text else "text differs"
    try:
        actual = _canonical_json(text)
    except (ValueError, RecursionError):
        return "invalid JSON"
    if check.kind == "json_equals" and actual != _canonical_json(expected):
        return "JSON differs"
    return ""


async def evaluate_checks(
    specs: list[dict[str, Any]], guard: PathGuard, db: Database, attempt: TaskAttemptRecord
) -> list[dict[str, Any]]:
    checks = [AcceptanceCheck.model_validate(spec) for spec in specs]
    results = (
        await _tool_results(db, attempt)
        if any(check.kind in {"file_written", "command_success"} for check in checks)
        else []
    )
    outcomes: list[dict[str, Any]] = []
    for index, check in enumerate(checks, 1):
        label = f"#{index} {check.kind}" + (f" {check.path}" if check.path else "")
        try:
            reason = await asyncio.to_thread(_failure, check, guard, results)
        except (PathAccessError, OSError, ValueError, RuntimeError):
            reason = "verification unavailable: path denied or unreadable"
        outcomes.append({"check": label, "passed": not reason, "reason": reason})
    return outcomes
