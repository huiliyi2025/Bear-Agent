from bear_agent.context.builder import fold_repeated_outputs
from bear_agent.core.messages import Message, ToolMessage


def test_reversible_view() -> None:
    body = "0123456789" * 200
    history: list[Message] = [
        ToolMessage.of("first", body),
        ToolMessage.of("other", body + "!"),
        ToolMessage.of("last", body),
        ToolMessage.of("err", body, is_error=True),
    ]
    view = fold_repeated_outputs(history)
    ref = view[0].tool_result()
    assert ref and ref.tool_call_id == "first" and "last" in ref.content
    assert view[1:] == history[1:]
    assert history[0] == ToolMessage.of("first", body)
