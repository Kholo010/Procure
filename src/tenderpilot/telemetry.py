"""Allowlisted telemetry. No graph arguments, document data or exception messages."""

import logging
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Literal
from uuid import UUID, uuid4

from langchain_core.callbacks import UsageMetadataCallbackHandler
from langchain_core.runnables import RunnableConfig
from langsmith import Client, tracing_context
from pydantic import Field, SecretStr, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict, SettingsError

if TYPE_CHECKING:
    from tenderpilot.application.repositories import WorkflowRecords
from tenderpilot.domain import models as m

logger = logging.getLogger(__name__)
type Sessions = Callable[[], AbstractContextManager[WorkflowRecords]]
type Kind = Literal["chain", "tool", "retriever", "llm"]
ACTIONS = frozenset(
    {
        "discover",
        "rank",
        "evaluate",
        "prepare",
        "documents",
        "submit",
        "monitor",
        "input",
        "approval",
        "finish",
        "stop",
        "review",
        "failure",
        "resume",
    }
)
NAMES = (
    ACTIONS
    | {
        "search_tenders",
        "extract_tender_requirements",
        "evaluate_tender_eligibility",
        "find_missing_documents",
        "search_business_documents",
        "get_document_metadata",
        "get_tender_details",
        "get_business_profile",
        "missing_categories",
        "download_tender_documents",
        "check_document_expiry",
        "retrieve_business_information",
        "list_business_documents",
    }
    | {
        "workflow",
        "follow_up",
        "worker",
        "supervisor",
        "retrieval",
        "chat",
        "interrupt",
        "recovery",
        "duplicate_prevented",
        "classify",
        "draft",
        "critique",
        "tool",
        "retry",
        "decision",
    }
)


class Prices(m.Value):
    input_usd: Decimal = Field(ge=0, allow_inf_nan=False)
    output_usd: Decimal = Field(ge=0, allow_inf_nan=False)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)
    langsmith_tracing: bool = False
    langsmith_api_key: SecretStr | None = None
    langsmith_project: str = Field(default="tenderpilot-local", pattern=r"^[A-Za-z0-9_-]{1,80}$")
    llm_prices: dict[str, Prices] = Field(default_factory=dict)

    @property
    def enabled(self) -> bool:
        return bool(
            self.langsmith_tracing
            and self.langsmith_api_key
            and self.langsmith_api_key.get_secret_value().strip()
        )


def settings() -> Settings:
    try:
        return Settings()
    except (ValidationError, SettingsError):
        logger.warning("Invalid telemetry settings. Remote export disabled.")
        return Settings.model_construct()


@dataclass
class Span:
    name: str
    kind: Kind
    parent: UUID | None
    id: UUID = field(default_factory=uuid4)
    start: datetime = field(default_factory=m.now)
    end: datetime | None = None
    failed: bool = False
    inputs: int = 0
    outputs: int = 0
    cost: Decimal | None = None

    def usage(self, callback: UsageMetadataCallbackHandler, config: Settings) -> None:
        cost = Decimal(0)
        priced = bool(callback.usage_metadata)
        for model, values in callback.usage_metadata.items():
            inp, out = values["input_tokens"], values["output_tokens"]
            self.inputs += inp
            self.outputs += out
            rates = config.llm_prices.get(model)
            if rates and not (values.get("input_token_details") or {}).get("cache_read"):
                cost += (inp * rates.input_usd + out * rates.output_usd) / 1_000_000
            else:
                priced = False
        if priced:
            self.cost = cost


@dataclass
class Trace:
    config: Settings = field(default_factory=settings)
    spans: list[Span] = field(default_factory=list)

    def metrics(self, owner: UUID, key: UUID) -> m.InvocationMetrics:
        names = [span.name for span in self.spans]
        calls = [span for span in self.spans if span.kind == "llm"]
        return m.InvocationMetrics(
            business_id=owner,
            execution_id=key,
            retries=names.count("retry"),
            duplicates_prevented=names.count("duplicate_prevented"),
            recovered=sum(s.name == "recovery" and not s.failed for s in self.spans),
            unrecovered=sum(s.name == "recovery" and s.failed for s in self.spans),
            llm_calls=len(calls),
            missing_usage=sum(not (s.inputs or s.outputs) for s in calls),
            input_tokens=sum(s.inputs for s in calls),
            output_tokens=sum(s.outputs for s in calls),
            estimated_usd=sum((s.cost for s in calls if s.cost is not None), Decimal(0))
            if calls and all(s.cost is not None for s in calls)
            else None,
        )

    def export(self) -> None:
        key = self.config.langsmith_api_key
        if not self.config.enabled or not key or not self.spans:
            return
        try:
            client = Client(
                api_key=key.get_secret_value(),
                omit_traced_runtime_info=True,
                hide_inputs=True,
                hide_outputs=True,
                auto_batch_tracing=True,
                timeout_ms=3000,
            )
            try:
                self.send(client)
            finally:
                client.close(timeout=3)
        except Exception:  # noqa: BLE001
            logger.warning("Telemetry export unavailable.")

    def send(self, client: Client) -> None:
        orders: dict[UUID, str] = {}
        for item in self.spans:
            prefix = orders[item.parent] + "." if item.parent else ""
            orders[item.id] = prefix + item.start.strftime("%Y%m%dT%H%M%S%fZ") + str(item.id)
            client.create_run(
                name=item.name if item.name in NAMES else "tool",
                run_type=item.kind,
                inputs={},
                outputs={},
                project_name=self.config.langsmith_project,
                id=item.id,
                trace_id=self.spans[0].id,
                parent_run_id=item.parent,
                dotted_order=orders[item.id],
                start_time=item.start,
                end_time=item.end,
                error="failed" if item.failed else None,
                extra={"metadata": {"input_tokens": item.inputs, "output_tokens": item.outputs}},
            )


_current: ContextVar[Trace | None] = ContextVar("trace", default=None)
_parent: ContextVar[UUID | None] = ContextVar("parent_span", default=None)


@contextmanager
def span(name: str, kind: Kind = "chain") -> Generator[Span]:
    trace = _current.get()
    root = trace is None
    if trace is None:
        trace = Trace()
    item = Span(name, kind, _parent.get())
    trace.spans.append(item)
    token = _current.set(trace)
    parent = _parent.set(item.id)
    try:
        with tracing_context(enabled=False):
            yield item
    except BaseException:
        item.failed = True
        raise
    finally:
        item.end = m.now()
        _parent.reset(parent)
        _current.reset(token)
        if root:
            trace.export()


def event(name: str, *, failed: bool = False) -> None:
    with span(name) as item:
        item.failed = failed


@contextmanager
def chat_call() -> Generator[RunnableConfig]:
    usage = UsageMetadataCallbackHandler()
    with span("chat", "llm") as item:
        try:
            yield {"callbacks": [usage]}
        finally:
            trace = _current.get()
            if trace:
                item.usage(usage, trace.config)


@contextmanager
def invocation(
    sessions: Sessions, owner: UUID, key: UUID, *, follow_up: bool = False
) -> Generator[None]:
    with span("follow_up" if follow_up else "workflow"):
        try:
            yield
        finally:
            trace = _current.get()
            if trace:
                try:
                    with sessions() as repo:
                        if repo.get(m.AgentExecution, key):
                            repo.add(trace.metrics(owner, key))
                except Exception:  # noqa: BLE001
                    logger.warning("Operational counters unavailable.")
