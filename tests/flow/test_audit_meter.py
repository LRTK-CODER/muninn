from types import SimpleNamespace

from langchain_core.messages import HumanMessage, ToolMessage

from muninn.core.pricing import Price, Rates
from muninn.flow.audit import MAIN, _Meter
from muninn.flow.ports import CallSource
from muninn.flow.transcript import Transcript


def meter() -> tuple[_Meter, Transcript, list[dict[str, object]]]:
    lines: list[dict[str, object]] = []
    transcript = Transcript(
        SimpleNamespace(append_message=lambda run, node, line: lines.append(line)),
        "run",
        "node",
        Price(Rates(1.0, 1.0, 1.0)),
    )
    return _Meter(transcript), transcript, lines


def test_a_tool_reply_with_the_text_of_a_send_back_is_still_a_tool_reply() -> None:
    text = "muninn checked your reply: it is not valid JSON (x)."
    audit_meter, transcript, lines = meter()

    audit_meter.sent_back(MAIN, text)
    audit_meter.replied(MAIN, ToolMessage(content=text, tool_call_id="call-1"))

    assert [line["role"] for line in lines] == ["tool"]
    assert transcript.tool_calls == 1


def test_the_message_muninn_sent_is_recorded_as_muninns() -> None:
    text = "muninn checked your reply: it is not valid JSON (x)."
    audit_meter, transcript, lines = meter()

    audit_meter.sent_back(MAIN, text)
    audit_meter.starting(MAIN, CallSource.AGENT, [HumanMessage(content=text)])

    assert [line["role"] for line in lines] == ["muninn"]
    assert transcript.send_backs == 1
