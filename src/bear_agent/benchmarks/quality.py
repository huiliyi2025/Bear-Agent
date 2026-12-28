"""Fixed, isolated file tasks with a separate, non-model answer key."""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from bear_agent.benchmarks.fixtures import ScriptedProvider, new_session, text_script, tool_script
from bear_agent.bootstrap import build_container
from bear_agent.config.models import Settings
from bear_agent.core.modes import PermissionMode
from bear_agent.tasks.checks import evaluate_checks
from bear_agent.tasks.models import AcceptanceCheck, PlanDraft, TaskSpec


@dataclass(frozen=True)
class Case:
    name: str
    prompt: str
    source: str
    expected: str
    output: str = "answer.json"


CASES = (
    Case(
        "count",
        "Count occurrences of each word as a JSON object.",
        "bear fox bear owl fox bear",
        '{"bear":3,"fox":2,"owl":1}',
    ),
    Case(
        "sort",
        "Sort these integers numerically, preserving duplicates, as a JSON array.",
        "10 -1 2 2 0",
        "[-1,0,2,2,10]",
    ),
    Case(
        "unique",
        "Remove duplicate lines, preserving order. Return a JSON array.",
        "蓝\n红\n蓝\n绿\n",
        '["蓝","红","绿"]',
    ),
    Case(
        "csv",
        "Convert the CSV to a JSON array of objects. Use integer ages.",
        'name,age\n"Li, Mei",20\nChen,19\n',
        '[{"name":"Li, Mei","age":20},{"name":"Chen","age":19}]',
    ),
    Case(
        "filter",
        "Extract the IDs of enabled records into a JSON array.",
        '[{"id":7,"enabled":false},{"id":4,"enabled":true}]',
        "[4]",
    ),
    Case(
        "merge",
        "Merge these two JSON objects. The second wins conflicts.",
        '[{"a":1,"b":2},{"b":3,"c":4}]',
        '{"a":1,"b":3,"c":4}',
    ),
    Case(
        "fix_json",
        "Repair the invalid JSON without changing keys or data.",
        '{"retries":3,"debug":false,}',
        '{"retries":3,"debug":false}',
    ),
    Case(
        "totals",
        "Sum the second column by category into a JSON object.",
        "books 12\nfood 3\nbooks -2\n",
        '{"books":10,"food":3}',
    ),
    Case(
        "rename",
        "Rename the Python function add to plus and its call. Preserve all other text.",
        "def add(a, b):\n    return a + b\n\nprint(add(1, 2))\n",
        "def plus(a, b):\n    return a + b\n\nprint(plus(1, 2))\n",
        "answer.py",
    ),
    Case(
        "patch",
        "Fix only the subtraction bug in this addition function. Preserve all other text.",
        "def add(a, b):\n    return a - b\n",
        "def add(a, b):\n    return a + b\n",
        "answer.py",
    ),
)


def _offline(case: Case) -> ScriptedProvider:
    # Exercise one deliberate failed assertion. These answers measure plumbing only.
    scripts = [tool_script("read", "read_file", {"path": "input.txt"})]
    outputs = [case.expected]
    if case.name == "fix_json":
        outputs.insert(0, case.source)
    for i, content in enumerate(outputs):
        scripts.extend(
            [
                tool_script(f"write-{i}", "write_file", {"path": case.output, "content": content}),
                tool_script(
                    f"finish-{i}",
                    "task_complete",
                    {"summary": "Wrote output", "evidence": [case.output]},
                ),
                text_script("Done"),
            ]
        )
    return ScriptedProvider(scripts)


async def _run_case(case: Case, root: Path, real: Settings | None) -> dict[str, Any]:
    workspace = root / "work"
    workspace.mkdir()
    (workspace / "input.txt").write_text(case.source, encoding="utf-8")
    settings = Settings()
    if real is not None:
        settings.providers = {real.agent.default_provider: real.provider().model_copy(deep=True)}
        settings.agent.default_provider = real.agent.default_provider
        settings.agent.default_model = real.agent.default_model
        settings.agent.stream = real.agent.stream
        settings.secrets = real.secrets.model_copy(deep=True)
    settings.agent.provider_fallback_enabled = False
    settings.agent.permission_mode = PermissionMode.AUTO
    settings.agent.max_tool_calls = 20
    settings.agent.max_run_seconds = 120
    settings.storage.data_dir = root / "data"
    settings.tasks.max_attempts = 2
    settings.tasks.max_task_turns = 8
    settings.shell.enabled = settings.plugins.enabled = settings.mcp.enabled = (
        settings.hooks.enabled
    ) = False
    settings.observability.enabled = False
    container = build_container(settings, cwd=workspace, provider=None if real else _offline(case))
    try:
        await container.startup()
        session = await new_session(container)
        is_json = case.output.endswith(".json")
        checks = [AcceptanceCheck(kind="file_written", path=case.output)]
        if is_json:
            checks.append(AcceptanceCheck(kind="json_valid", path=case.output))
        task = TaskSpec(
            key="T1",
            title=case.name,
            verification="evidence",
            checks=checks,
            description=f"Read input.txt. {case.prompt} Write only {case.output}.",
            acceptance_criteria="Leave input.txt unchanged. Call task_complete after writing the answer.",
        )
        await container.tasks.create_plan(
            session.id, PlanDraft(goal=task.description, tasks=[task]), source="system"
        )
        start = time.perf_counter()
        report = await container.runtime.run_plan(session.id)
        seconds = time.perf_counter() - start
        stored = (await container.tasks.list_tasks(session.id))[0]
        attempts = await container.tasks.attempts(stored.id)
        usage = await container.sessions.usage_summary(session.id)
        calls = await container.sessions.tool_calls_for(session.id)
        # Only the grader sees the reference answer. Never execute generated source.
        grade = [
            {
                "kind": "json_equals" if is_json else "file_equals",
                "path": case.output,
                "value": case.expected,
            },
            {"kind": "file_equals", "path": "input.txt", "value": case.source},
        ]
        outcomes = (
            await evaluate_checks(grade, container.path_guard, container.sessions.db, attempts[-1])
            if attempts
            else []
        )
        failures = [
            item["check"] + ": " + item["reason"] for item in outcomes if not item["passed"]
        ]
        if report.status != "completed":
            failures.append(f"plan {report.status}")
        if any(p.name not in {"input.txt", case.output} for p in workspace.iterdir()):
            failures.append("unexpected workspace changes")
        passed = bool(outcomes) and not failures
        return {
            "case": case.name,
            "passed": passed,
            "plan_status": report.status,
            "attempts": len(attempts),
            "tool_calls": len(calls),
            "seconds": round(seconds, 3),
            "tokens": usage.usage.total_tokens or None,
            "failures": failures,
            "checks_by_attempt": [a.verification.get("checks", []) for a in attempts],
        }
    finally:
        await container.close()


async def evaluate(real: Settings | None = None, case_name: str | None = None) -> dict[str, Any]:
    selected = [case for case in CASES if case_name is None or case.name == case_name]
    if not selected:
        raise ValueError("unknown case; choose from " + ", ".join(c.name for c in CASES))
    if real is not None:
        real.validate_ready()
    rows: list[dict[str, Any]] = []
    for case in selected:
        with TemporaryDirectory(prefix="bear-eval-") as temp:
            rows.append(await _run_case(case, Path(temp), real))
    total = len(rows)
    passed = sum(r["passed"] for r in rows)
    retries = [r for r in rows if r["attempts"] > 1]
    return {
        "mode": "real" if real else "scripted",
        "model": real.agent.default_model if real else "scripted",
        "total": total,
        "passed": passed,
        "success_rate": passed / total,
        "first_pass_rate": sum(r["passed"] and r["attempts"] == 1 for r in rows) / total,
        "retried": len(retries),
        "repair_rate": sum(r["passed"] for r in retries) / len(retries) if retries else None,
        "mean_seconds": round(sum(r["seconds"] for r in rows) / total, 3),
        "mean_tool_calls": sum(r["tool_calls"] for r in rows) / total,
        "total_tokens": sum(r["tokens"] for r in rows)
        if all(r["tokens"] is not None for r in rows)
        else None,
        "cases": rows,
    }
