from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx
from typer.testing import CliRunner

from bear_agent.benchmarks.quality import evaluate
from bear_agent.ui.cli.main import app


def test_scripted_eval_cli_and_export(tmp_path: Path) -> None:
    output = tmp_path / "report.json"
    with respx.mock(assert_all_mocked=True) as router:
        result = CliRunner().invoke(app, ["eval", "--json", "-o", str(output)])
        assert not router.calls
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report == json.loads(output.read_text(encoding="utf-8"))
    assert report["mode"] == "scripted"
    assert report["passed"] == report["total"] == 10
    assert report["first_pass_rate"] == 0.9
    assert report["repair_rate"] == 1 and report["retried"] == 1
    assert report["mean_tool_calls"] == 3.2
    repair = next(row for row in report["cases"] if row["case"] == "fix_json")
    assert repair["checks_by_attempt"][0][1]["reason"] == "invalid JSON"


async def test_eval_config_errors_before_network(settings) -> None:
    settings.provider().api_key = None
    with pytest.raises(ValueError, match="no API key"):
        await evaluate(settings, "patch")
    with pytest.raises(ValueError, match="unknown case"):
        await evaluate(case_name="missing")


def _response(name: str = "", **arguments: str) -> httpx.Response:
    message = {"role": "assistant", "content": "done"}
    if name:
        message["tool_calls"] = [
            {
                "id": name,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)},
            }
        ]
    return httpx.Response(
        200,
        json={
            "choices": [{"message": message, "finish_reason": "tool_calls" if name else "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 3},
        },
    )


@pytest.mark.parametrize("answer,passed", [("[1,2]", False), ("[-1,0,2,2,10]", True)])
async def test_provider_path_uses_independent_grader(settings, answer: str, passed: bool) -> None:
    settings.agent.stream = False
    with respx.mock() as router:
        route = router.post("http://fake.local/v1/chat/completions").mock(
            side_effect=[
                _response("read_file", path="input.txt"),
                _response("write_file", path="answer.json", content=answer),
                _response(
                    "task_complete", summary="I sorted the numbers", evidence=["answer.json"]
                ),
                _response(),
            ]
        )
        report = await evaluate(settings, "sort")
        assert route.call_count == 4
        request = json.loads(route.calls[0].request.content)
        assert "[-1,0,2,2,10]" not in json.dumps(request["messages"])
        assert "bash" not in {tool["function"]["name"] for tool in request["tools"]}
    assert settings.shell.enabled and not settings.storage.data_dir.exists()
    assert report["cases"][0]["plan_status"] == "completed"
    assert report["cases"][0]["passed"] is passed
    assert report["total_tokens"] == 52
    assert report["repair_rate"] is None
