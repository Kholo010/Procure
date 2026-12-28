"""Independent simulated inbox worker. Run with python -m tenderpilot.monitor."""

import logging
import sys
from collections.abc import Callable, Generator
from contextlib import contextmanager
from uuid import UUID

from apscheduler.schedulers.blocking import BlockingScheduler
from langchain_openai import ChatOpenAI
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from tenderpilot.agents.follow_up import FollowUps
from tenderpilot.agents.response_classifier import ChatResponseClassifier
from tenderpilot.application.repositories import WorkflowRecords
from tenderpilot.application.responses import ResponseClassifier, ResponseProvider
from tenderpilot.bootstrap import DocumentSettings, Workspace
from tenderpilot.domain import models as m
from tenderpilot.infrastructure.database import DatabaseSettings, connect
from tenderpilot.infrastructure.inbox import SimulatedInbox
from tenderpilot.infrastructure.workflows import PreparationRepository, checkpointer, thread_lock

logger = logging.getLogger(__name__)


class MonitorSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)
    response_poll_seconds: int = Field(default=30, ge=1, le=86400)
    response_chat_model: str = ""


@contextmanager
def follow_ups(
    settings: DatabaseSettings,
    owner: UUID,
    classifier: ResponseClassifier | None = None,
    *,
    authorize: Callable[[UUID, UUID], bool] | None = None,
) -> Generator[FollowUps]:
    @contextmanager
    def session() -> Generator[WorkflowRecords]:
        with connect(settings) as db:
            yield PreparationRepository(db, owner, lock_reads=True)

    with checkpointer(settings) as saver:
        yield FollowUps(
            owner,
            session,
            saver,
            lambda key: thread_lock(settings, owner, key),
            classifier,
            authorize=authorize,
        )


def poll(provider: ResponseProvider, workflows: FollowUps) -> int:
    handled = 0
    for key in provider.pending():
        try:
            workflows.process(key)
            provider.acknowledge(key)
            handled += 1
        except Exception:  # noqa: BLE001 - isolate jobs without logging sensitive provider errors
            logger.warning("Response processing deferred for event %s", key)
    return handled


def run_once() -> int:
    settings = DatabaseSettings()
    owner = Workspace().business_id
    model = MonitorSettings().response_chat_model
    classifier = None
    if not Workspace().tenderpilot_demo and model and (key := DocumentSettings().openai_api_key):
        classifier = ChatResponseClassifier(
            ChatOpenAI(model=model, api_key=key, timeout=20, max_retries=1)
        )
    with follow_ups(settings, owner, classifier) as workflows:
        return poll(SimulatedInbox(settings, owner), workflows)


def tick() -> None:
    try:
        run_once()
    except Exception:  # noqa: BLE001 - isolate jobs without logging sensitive provider errors
        logger.warning("Inbox unavailable. Check worker configuration and database health.")


def scheduler(seconds: int, job: Callable[[], None] = tick) -> BlockingScheduler:
    worker = BlockingScheduler(timezone="Africa/Johannesburg")
    worker.add_job(
        job,
        "interval",
        seconds=seconds,
        id="response-inbox",
        next_run_time=m.now(),
        coalesce=True,
        max_instances=1,
    )
    return worker


if __name__ == "__main__":
    if "--once" in sys.argv:
        tick()
    else:
        scheduler(MonitorSettings().response_poll_seconds).start()
