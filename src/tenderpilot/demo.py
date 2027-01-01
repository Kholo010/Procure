"""Offline, fictional inputs. All decisions still go through the real graph policy."""

from datetime import timedelta
from functools import partial
from typing import Any
from uuid import UUID

from tenderpilot.agents.contracts import Evaluation, Finding, Preparation, Review, Route
from tenderpilot.application.documents import Library, PipelineOptions
from tenderpilot.domain import models as m
from tenderpilot.infrastructure.database import DatabaseSettings, connect
from tenderpilot.infrastructure.document_store import PgDocuments
from tenderpilot.infrastructure.extraction import extract, validate
from tenderpilot.infrastructure.repositories import PostgresRepository


class DemoReasoning:
    def decide(self, context: dict[str, Any]) -> Route:
        text = context["objective"].lower()
        goal = context["goal"] or next(
            (
                g
                for word, g in [
                    ("simulate", "simulate"),
                    ("prepare", "prepare"),
                    ("draft", "prepare"),
                    ("evaluate", "evaluate"),
                    ("compliance", "gaps"),
                    ("documents", "gaps"),
                    ("find", "find"),
                    ("search", "find"),
                    ("tenders", "find"),
                ]
                if word in text
            ),
            "unsupported",
        )
        actions = context["allowed"][goal]
        action = next(
            (
                a
                for a in (
                    "discover",
                    "evaluate",
                    "rank",
                    "prepare",
                    "input",
                    "approval",
                    "submit",
                    "monitor",
                    "finish",
                    "documents",
                )
                if a in actions
            ),
            "stop",
        )
        plan = [action]
        if goal == "ranked_draft" and action in {"discover", "evaluate", "rank"}:
            stages = ["discover", "evaluate", "rank", "prepare"]
            plan = stages[stages.index(action) :]
        return Route.model_validate(
            {
                "goal": goal,
                "action": action,
                "plan": plan,
                "categories": [],
                "summary": {
                    "discover": "search catalogue",
                    "evaluate": "review opportunities",
                    "rank": "rank eligible tenders",
                    "prepare": "assemble draft",
                    "input": "request input",
                    "approval": "request approval",
                    "submit": "simulate approved package",
                    "monitor": "check responses",
                    "finish": "objective met",
                    "documents": "check evidence",
                    "stop": "unsafe or unsupported",
                }[action],
            }
        )

    def evaluate(self, context: dict[str, Any]) -> Evaluation:
        return Evaluation(
            fit="suitable" if "transport" in context["title"].lower() else "unsuitable"
        )

    def prepare(self, context: dict[str, Any]) -> Preparation:
        return Preparation(ordered_requirements=list(context["requirements"]), focus="delivery")

    def review(self, context: dict[str, Any]) -> Review:
        return Review(
            findings=[
                Finding(requirement_id=key, issue="pass" if value["response"] else "inadequate")
                for key, value in context["responses"].items()
            ]
        )


def seed(owner: UUID) -> None:
    with connect(DatabaseSettings()) as db:
        repo = PostgresRepository(db, owner)
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(owner),))
        if repo.get(m.BusinessProfile, owner):
            return
        repo.add(
            m.BusinessProfile(
                id=owner,
                registered_name="Marula Moon Passenger Services (Pty) Ltd",
                trading_name="Marula Moon Transport",
                registration_number="2016/000000/07",
                address="14 Fictional Crescent, Midrand",
                province=m.Province.GP,
                contact_person="Naledi Molefe",
                email="naledi@example.org",
                telephone="011 000 0000",
                insurance=("Passenger liability",),
                capability=m.BusinessCapability(
                    industry="Passenger transport",
                    services=("Staff shuttles", "Learner transport"),
                    areas_serviced=("Gauteng", "Mpumalanga"),
                    years_in_operation=9,
                    resources_and_capacity="Six buses and eight drivers",
                ),
                preferences=m.TenderPreferences(
                    provinces=(m.Province.GP, m.Province.MP), industries=("Passenger transport",)
                ),
            )
        )
        library = Library(
            PgDocuments(db, owner), PipelineOptions(), validate, partial(extract, ocr=None), None
        )
        docs = []
        for label in [
            "Company profile",
            "Insurance certificate",
            "Company registration certificate",
            "Tax compliance",
        ]:
            text = f"{label}\nMarula Moon Passenger Services (Pty) Ltd\nFictional only"
            if label == "Tax compliance":
                text += "\nExpiry date: 2021-01-01"
            doc, _ = library.upload(label + ".txt", text.encode())
            docs.append(repo.update(doc.model_copy(update={"status": m.DocumentStatus.VERIFIED})))
        for idx, (title, issuer, province, days) in enumerate(
            [
                (
                    "Staff transport and shuttle services",
                    "Thaba District Council",
                    m.Province.GP,
                    12,
                ),
                (
                    "Learner transport for rural schools",
                    "Lethabo Education Agency",
                    m.Province.MP,
                    19,
                ),
                (
                    "Passenger transport for clinic visits",
                    "Maluti Health Network",
                    m.Province.FS,
                    28,
                ),
                ("Staff transport for night shifts", "Thaba District Council", m.Province.GP, 42),
                ("Supply of office stationery", "Lethabo Education Agency", m.Province.MP, 21),
            ],
            1,
        ):
            ref = f"DEMO-0{idx}"
            tender = m.TenderOpportunity(
                business_id=owner,
                reference=ref,
                title=title,
                issuer=issuer,
                province=province,
                industry="Passenger transport" if "transport" in title else "Stationery",
                closes_at=(m.now() + timedelta(days=days)).replace(
                    hour=9, minute=0, second=0, microsecond=0
                ),
                source_url=f"https://example.org/tenders/{ref}",
            )
            repo.add(tender)
            for doc in docs[:2]:
                req = m.TenderRequirement(
                    business_id=owner,
                    opportunity_id=tender.id,
                    mandatory=True,
                    description=f"Provide a {doc.category.value.lower()}",
                    source_locator=f"{ref} · Annex A",
                    required_attachments=(doc.category,),
                    supporting_document_ids=(doc.id,),
                )
                repo.add(req)
                if "clinic" not in title and "stationery" not in title:
                    repo.add(
                        m.EligibilityAssessment(
                            business_id=owner,
                            requirement_id=req.id,
                            document_id=doc.id,
                            evidence_locator="Line 1",
                            rationale="Verified fictional sample",
                            status=m.Eligibility.ELIGIBLE,
                        )
                    )
