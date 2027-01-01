from contextlib import nullcontext
from decimal import Decimal
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import pytest
from agent_support import Records
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, LLMResult
from langgraph.checkpoint.memory import InMemorySaver
from langsmith import utils

from tenderpilot import telemetry as tel
from tenderpilot.agents.contracts import ChatReasoning
from tenderpilot.agents.workflows import Scenario, Workflows
from tenderpilot.domain import models as m
from tenderpilot.metrics import report


def test_trace_minimization(
    monkeypatch: pytest.MonkeyPatch,
    transport: m.BusinessProfile,
    tender: m.TenderOpportunity,
    reasoner: Mock,
) -> None:
    client = Mock()
    monkeypatch.setattr(tel, "Client", client)
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    with tel.span("workflow"):
        tel.event("secret")
    client.assert_not_called()
    monkeypatch.setenv("LANGSMITH_API_KEY", "fake-secret")
    repo = Records()
    repo.add(transport)
    repo.add(tender)
    service = Workflows(
        transport.id,
        lambda: nullcontext(repo),
        reasoner,
        InMemorySaver(),
        lock=lambda _k: nullcontext(),
        authorize=lambda _b, _u: False,
    )
    result = service.start(
        "Find secret business name and confidential pricing", scenarios=(Scenario.SOURCE_TIMEOUT,)
    )
    assert result["status"] == "completed"
    calls = [c.kwargs for c in client.return_value.create_run.call_args_list]
    assert {c["name"] for c in calls} >= {
        "workflow",
        "supervisor",
        "worker",
        "search_tenders",
        "evaluate",
        "recovery",
    }
    assert len({c["trace_id"] for c in calls}) == 1
    assert all(c["inputs"] == c["outputs"] == {} for c in calls)
    for forbidden in [
        "secret",
        "pricing",
        transport.email,
        str(transport.id),
        result["workflow_id"],
        tender.title,
    ]:
        assert forbidden not in str(calls)
    assert report(repo).recovered == 1
    client.return_value.create_run.side_effect = RuntimeError("private exception")
    tel.event("secret")
    assert client.return_value.create_run.call_args.kwargs["name"] == "tool"


def test_usage_and_cost(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PRICES", '{"test":{"input_usd":2,"output_usd":4}}')
    owner, key = uuid4(), uuid4()
    repo = Records()
    assert report(repo).error_recovery_rate is None
    repo.add(m.AgentExecution(id=key, thread_id=key, business_id=owner, agent="supervisor"))
    model = Mock()

    def invoke(_messages: list[object], config: dict[str, Any]) -> dict[str, str]:
        assert not utils.tracing_is_enabled()
        msg = AIMessage(
            content="private",
            response_metadata={"model_name": "test"},
            usage_metadata={"input_tokens": 100, "output_tokens": 40, "total_tokens": 140},
        )
        config["callbacks"][0].on_llm_end(LLMResult(generations=[[ChatGeneration(message=msg)]]))
        return {"fit": "suitable"}

    model.with_structured_output.return_value.invoke.side_effect = invoke
    with tel.invocation(lambda: nullcontext(repo), owner, key):
        ChatReasoning(model).evaluate({})
        tel.event("recovery", failed=True)
    stats = report(repo)
    assert stats.llm_calls == 1
    assert stats.estimated_usd == Decimal("0.00036")
    assert stats.input_tokens == 100
    assert stats.output_tokens == 40
    assert stats.error_recovery_rate == 0
    with tel.invocation(lambda: nullcontext(repo), owner, key), tel.chat_call():
        pass
    assert report(repo).missing_usage == 1
    assert report(repo).estimated_usd is None


def test_invalid_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PRICES", "invalid")
    assert not tel.settings().enabled


def test_exception_is_redacted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGSMITH_API_KEY", "synthetic")
    client = Mock()
    monkeypatch.setattr(tel, "Client", client)
    msg = "private"
    with (
        pytest.raises(ValueError, match="private"),
        tel.span("workflow"),
        tel.span("retrieval", "retriever"),
    ):
        raise ValueError(msg)
    calls = client.return_value.create_run.call_args_list
    assert len(calls) == 2
    assert "private" not in str(calls)
    assert all(c.kwargs["error"] == "failed" for c in calls)


def test_sdk_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    """Inspect the installed SDK transformation with network delivery replaced."""
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGSMITH_API_KEY", "synthetic")
    monkeypatch.setenv("LANGSMITH_REVISION_ID", "private")
    sdk = tel.Client(
        api_key="synthetic",
        auto_batch_tracing=False,
        hide_inputs=True,
        hide_outputs=True,
        omit_traced_runtime_info=True,
        info={},
    )
    outbound = Mock()
    monkeypatch.setattr(tel.Client, "_create_run", outbound)
    monkeypatch.setattr(tel, "Client", Mock(return_value=sdk))
    with tel.span("workflow"):
        tel.event("private")
    assert outbound.call_count == 2
    payload = outbound.call_args.args[0]
    assert payload["name"] == "tool"
    assert not payload["inputs"]
    assert not payload["outputs"]
    assert "private" not in str(payload)


def test_unpriced_usage() -> None:
    callback = tel.UsageMetadataCallbackHandler()
    callback.usage_metadata["other"] = {"input_tokens": 4, "output_tokens": 2, "total_tokens": 6}
    item = tel.Span("chat", "llm", None)
    item.usage(callback, tel.settings())
    assert item.inputs == 4
    assert item.cost is None
