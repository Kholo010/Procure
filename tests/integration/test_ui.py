import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest
from streamlit.testing.v1 import AppTest

from tenderpilot import bootstrap, corrections, portal
from tenderpilot.bootstrap import Workspace
from tenderpilot.domain import models as m
from tenderpilot.infrastructure.database import DatabaseSettings, connect
from tenderpilot.infrastructure.migrate import migrate

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("RUN_DB_TESTS") != "1", reason="Requires disposable Compose database"
    ),
]


@pytest.fixture
def dashboard(monkeypatch: pytest.MonkeyPatch) -> AppTest:
    with connect(DatabaseSettings()) as db:
        migrate(db)
    base = uuid4()
    monkeypatch.setenv("BUSINESS_ID", str(base))
    monkeypatch.setenv("TENDERPILOT_DEMO", "true")
    monkeypatch.setenv("ENABLE_EMBEDDINGS", "true")
    assert Workspace().business_id != base
    page = AppTest.from_file(str(Path("app/Home.py").resolve()), default_timeout=15).run()
    assert not page.exception
    assert not page.error
    return page


def test_suggestions_and_navigation(dashboard: AppTest) -> None:
    dashboard.button[1].click().run()
    assert "30 days" in (dashboard.text_input[0].value or "")
    dashboard.button[4].click().run()
    assert not dashboard.exception
    dashboard.run()
    data = portal.overview()
    assert len(data.runs) == 1
    assert len(data.documents) == 4
    view = portal.inspect(data.runs[0])
    assert len(view.state["discovered"]) == 3
    for name in ["Profile", "1_Documents", "Activity", "3_Notifications"]:
        dashboard.switch_page(f"pages/{name}.py").run()
        assert not dashboard.exception
        assert not dashboard.error


def test_review_through_ui(dashboard: AppTest, monkeypatch: pytest.MonkeyPatch) -> None:
    token = uuid4().hex
    monkeypatch.setenv("REVIEWER_TOKEN", token)
    dashboard.switch_page("pages/Opportunities.py").run()
    assert not dashboard.exception
    assert len(dashboard.selectbox) == 4
    dashboard.button(key=f"simulation-{portal.catalogue()[0].tender.id}").click().run()
    assert not dashboard.exception
    dashboard.run()
    assert len(portal.overview().applications) == 1
    summary = portal.overview()
    assert summary.application_group("pending") == summary.applications
    assert portal.application_rows(summary)[0].status == "Awaiting approval"
    assert summary.application_group("progress") == summary.applications
    dashboard.switch_page("pages/2_Applications.py").run()
    assert not dashboard.exception
    assert dashboard.get("download_button")
    dashboard.text_input[-1].input("invalid")
    next(b for b in dashboard.button if b.label == "Approve draft review").click().run()
    assert dashboard.error
    assert portal.overview().submitted == 0
    dashboard.run()
    for label in ["Approve draft review", "Approve simulated submission"]:
        decision = next(b for b in dashboard.button if b.label == label)
        dashboard.text_input[-1].input(token)
        decision.click().run()
        assert not dashboard.exception
        assert not dashboard.error
    dashboard.run()
    summary = portal.overview()
    assert summary.submitted == 1
    submitted = portal.application_rows(summary)[0]
    assert submitted.status == "Submitted"
    assert submitted.app.opportunity_id not in {i.tender.id for i in portal.catalogue()}
    with pytest.raises(portal.ops.ExistingApplicationError):
        portal.start("Simulate", uuid4(), submitted.app.opportunity_id, simulate=True)
    assert summary.application_group("submitted") == summary.applications
    assert not summary.application_group("pending")
    assert not summary.application_group("progress")
    assert len(portal.overview().runs) == 1


def test_demo_profile_documents_and_recovery(
    dashboard: AppTest, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = uuid4().hex
    monkeypatch.setenv("REVIEWER_TOKEN", token)
    summary = portal.overview()
    assert summary.ready == 3
    assert summary.profile
    assert "Fictional" in (portal.open_document(summary.documents[0]).text or "")
    item = next(i for i in portal.catalogue() if i.tender.reference == "DEMO-03")
    waiting = portal.start("Prepare a tender", uuid4(), item.tender.id)
    assert waiting["task"] == "input"
    dashboard.switch_page("pages/Activity.py").run()
    assert not dashboard.exception
    data = portal.overview()
    run = data.runs[0]
    calls, recovered, checkpoints = portal.activity_counts(run, portal.inspect(run), data.events)
    assert calls > 0
    assert recovered == 0
    assert checkpoints > 0
    dashboard.run()
    assert portal.activity_counts(run, portal.inspect(run), data.events) == (
        calls,
        recovered,
        checkpoints,
    )
    dashboard.multiselect[0].select(summary.profile.id)
    dashboard.text_input[-1].input(token)
    next(b for b in dashboard.button if b.label == "Provide information").click().run()
    assert not dashboard.exception
    assert not dashboard.error
    data = portal.overview()
    assert len(data.runs) == 1
    view = portal.inspect(data.runs[0])
    assert view.state["application_version"] == 2
    assert view.state["task"] == "input"
    assert data.submitted == 0


def test_dashboard_document_viewer(dashboard: AppTest) -> None:
    dashboard.switch_page("pages/1_Documents.py").run()
    docs = portal.overview().documents
    assert docs
    for doc in docs:
        dashboard.button(key=f"view-{doc.id}").click().run()
        assert not dashboard.exception
        assert dashboard.get("download_button")
        assert any(doc.name in text.value for text in dashboard.text)


def test_application_selection_and_search(dashboard: AppTest) -> None:
    for item in portal.catalogue()[:2]:
        portal.start("Prepare an application", uuid4(), item.tender.id)
    rows = portal.application_rows(portal.overview())
    dashboard.switch_page("pages/2_Applications.py").run()
    assert not dashboard.exception
    assert [tab.label for tab in dashboard.tabs] == [
        "Overview",
        "Checklist",
        "Documents",
        "Activity",
    ]
    target = rows[1]
    dashboard.button(key=f"select-{target.app.id}").click().run()
    assert any(str(target.app.id) in entry.value for entry in dashboard.text)
    dashboard.text_input[0].input(rows[0].opportunity.tender.reference.lower()).run()
    assert any(str(rows[0].app.id) in entry.value for entry in dashboard.text)
    dashboard.text_input[0].input("no-matching-application").run()
    assert not dashboard.exception
    assert not dashboard.get("download_button")


def test_review_requested_information(dashboard: AppTest, monkeypatch: pytest.MonkeyPatch) -> None:
    token = uuid4().hex
    monkeypatch.setenv("REVIEWER_TOKEN", token)
    tender = next(i.tender for i in portal.catalogue() if i.tender.reference == "DEMO-03")
    portal.start("Prepare an application", uuid4(), tender.id)
    run = portal.overview().runs[0]
    view = portal.inspect(run)
    review = portal.input_review(view)
    assert len(review.evidence) == 2
    dashboard.switch_page("pages/2_Applications.py").run()
    next(b for b in dashboard.button if b.label == "Review requested information").click().run()
    assert not dashboard.exception
    assert not dashboard.error
    assert any("What the agent found" in h.value for h in dashboard.subheader)
    assert any("What's missing" in h.value for h in dashboard.subheader)
    for item in review.evidence:
        key = f"{view.interrupt_id}-{item.requirement.id}"
        doc = next(iter(item.candidates.values()))
        assert any(doc.name in t.value for t in dashboard.text)
        dashboard.selectbox(key=f"doc-{key}").select(doc.id)
        dashboard.text_input(key=f"loc-{key}").input("Line 1")
        dashboard.text_area(key=f"reason-{key}").input("Reviewed fictional sample against Annex A.")
    dashboard.checkbox(key=f"confirmed-{view.interrupt_id}").check()
    dashboard.text_input[-1].input(token)
    next(b for b in dashboard.button if b.label == "Provide information").click().run()
    assert not dashboard.exception
    assert not dashboard.error
    latest = portal.inspect(portal.overview().runs[0])
    assert latest.state["task"] == "review"
    assert latest.state["application_version"] == 2
    assert portal.overview().submitted == 0


@pytest.mark.usefixtures("dashboard")
def test_inline_corrections(monkeypatch: pytest.MonkeyPatch) -> None:
    token = uuid4().hex
    monkeypatch.setenv("REVIEWER_TOKEN", token)
    tender = next(i.tender for i in portal.catalogue() if i.tender.reference == "DEMO-03")
    with bootstrap.package_records() as repo:
        req = repo.find(m.TenderRequirement, opportunity_id=str(tender.id))[0]
        repo.update(req.model_copy(update={"required_fields": ("csd_number", "previous_projects")}))
    portal.start("Prepare an application", uuid4(), tender.id)
    view = portal.inspect(portal.overview().runs[0])
    review = portal.input_review(view)
    assert set(review.fields) == {"csd_number", "previous_projects"}
    changes = corrections.Changes(
        review.profile.version,
        fields={"csd_number": "MAAA0000000", "previous_projects": "Fictional transport project"},
        uploads=[("New evidence.txt", b"Fictional project reference for testing")],
    )
    with pytest.raises(PermissionError):
        portal.provide_information(view, "invalid", (), changes)
    with pytest.raises(portal.ops.PolicyError):
        portal.provide_information(view, token, (), changes)
    changes.confirmed = True
    changes.citations[req.id] = corrections.Citation(uuid4(), "Line 1", "Fictional evidence")
    with pytest.raises(portal.ops.PolicyError):
        portal.provide_information(view, token, (), changes)
    assert portal.input_review(view).profile == review.profile
    changes.citations.clear()
    result = portal.provide_information(view, token, (), changes)
    assert result["task"] == "input"
    saved = portal.overview()
    assert saved.profile
    assert saved.profile.csd_number == "MAAA0000000"
    assert saved.profile.capability.previous_projects == ("Fictional transport project",)
    assert (
        next(d for d in saved.documents if d.name == "New evidence.txt").status
        == m.DocumentStatus.UPLOADED
    )
    with pytest.raises(portal.ops.PolicyError):
        portal.provide_information(view, token, (), changes)


def test_in_progress_tender_moves_to_applications(
    dashboard: AppTest, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = uuid4().hex
    monkeypatch.setenv("REVIEWER_TOKEN", token)
    tender = portal.catalogue()[0].tender
    portal.start("Prepare an application", uuid4(), tender.id)
    summary = portal.overview()
    app = summary.applications[0]
    assert app.opportunity_id == tender.id
    assert tender.id not in {i.tender.id for i in portal.catalogue()}
    for command in ("Prepare an application", "Simulate submission"):
        with pytest.raises(portal.ops.ExistingApplicationError):
            portal.start(command, uuid4(), tender.id, simulate=True)
    with pytest.raises(portal.ops.ExistingApplicationError):
        portal.start(f"Prepare {tender.reference}", uuid4())
    assert len(portal.overview().runs) == 1
    dashboard.switch_page("pages/Opportunities.py").run()
    assert not dashboard.exception
    assert not dashboard.error
    assert all(
        b.key not in {f"prepare-{tender.id}", f"simulation-{tender.id}"} for b in dashboard.button
    )
    dashboard.switch_page("pages/2_Applications.py").run()
    assert not dashboard.exception
    assert any(b.label == "Add supporting documents" for b in dashboard.button)
    snapshot = portal.inspect(summary.runs[0])
    change = corrections.Changes(
        uploads=[("Extra evidence.txt", b"Fictional supporting information")]
    )
    result = portal.provide_information(snapshot, token, (), change)
    assert result["drafts"] == [str(app.id)]
    assert result["application_version"] == 2
    assert result["task"] == "review"
    assert portal.overview().submitted == 0
    updated = portal.application_rows(portal.overview())[0]
    assert [doc.name for doc in updated.review_files] == ["Extra evidence.txt"]
    dashboard.run()
    assert not dashboard.exception
    dashboard.toggle(key=f"review-{app.id}-{updated.review_files[0].id}").set_value(True).run()
    assert any("Fictional supporting information" in entry.value for entry in dashboard.text)
    found = portal.start("Find suitable tenders", uuid4())
    assert str(tender.id) not in found["discovered"]
    assert found["discovered"]


@pytest.mark.usefixtures("dashboard")
def test_concurrent_preparation() -> None:
    tender = portal.catalogue()[0].tender
    barrier = Barrier(2, timeout=10)

    def start() -> bool:
        barrier.wait()
        try:
            portal.start("Prepare an application", uuid4(), tender.id)
        except portal.ops.PolicyError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(start) for _ in range(2)]
        assert sum(job.result(timeout=30) for job in jobs) == 1
    data = portal.overview()
    assert len(data.applications) == 1
    assert len(data.runs) == 1


def test_document_filters_and_selection(dashboard: AppTest) -> None:
    dashboard.switch_page("pages/1_Documents.py").run()
    docs = portal.overview().documents
    expired = next(doc for doc in docs if doc.category == m.Category.TAX)
    dashboard.text_input[0].input("TAX").run()
    assert not dashboard.exception
    assert [b.key for b in dashboard.button if b.key and b.key.startswith("open-")] == [
        f"open-{expired.id}"
    ]
    dashboard.button(key=f"open-{expired.id}").click().run()
    assert dashboard.get("download_button")
    dashboard.text_input[0].input("").run()
    dashboard.checkbox(key="dc-all").check().run()
    assert not dashboard.exception
    next(b for b in dashboard.button if b.label == "Review selected (4)").click().run()
    assert dashboard.get("download_button")
    dashboard.button(key="upload-BBBEE").click().run()
    assert not dashboard.exception
    assert any(b.label == "Process upload" for b in dashboard.button)


def test_document_pagination(dashboard: AppTest) -> None:
    with bootstrap.document_library() as library:
        for n in range(6):
            library.upload(f"sample-{n}.txt", f"Fictional document {n}".encode())
    dashboard.switch_page("pages/1_Documents.py").run()
    assert not dashboard.exception
    dashboard.button(key="docs-chevron_right").click().run()
    assert not dashboard.exception
    assert len([b for b in dashboard.button if b.key and b.key.startswith("open-")]) == 2
    dashboard.button(key="docs-chevron_left").click().run()
    assert len([b for b in dashboard.button if b.key and b.key.startswith("open-")]) == 8


def test_opportunity_bookmarks(dashboard: AppTest, monkeypatch: pytest.MonkeyPatch) -> None:
    dashboard.switch_page("pages/Opportunities.py").run()
    assert not dashboard.exception
    assert [tab.label for tab in dashboard.tabs] == [
        "Overview",
        "Requirements",
        "Assessment",
        "Actions",
    ]
    tender = portal.catalogue()[1].tender
    dashboard.button(key=f"pick-{tender.id}").click().run()
    dashboard.button(key=f"save-{tender.id}").click().run()
    assert not dashboard.exception
    assert portal.saved_opportunities() == {tender.id}
    portal.set_saved(tender.id, saved=True)
    dashboard.checkbox[0].check().run()
    assert [b.key for b in dashboard.button if b.key and b.key.startswith("pick-")] == [
        f"pick-{tender.id}"
    ]
    dashboard.text_input[0].input("no such tender").run()
    assert not any(b.key and b.key.startswith("prepare-") for b in dashboard.button)
    with monkeypatch.context() as other:
        other.setenv("BUSINESS_ID", str(uuid4()))
        assert not portal.saved_opportunities()
        with pytest.raises(portal.ops.PolicyError):
            portal.set_saved(tender.id, saved=True)
    portal.set_saved(tender.id, saved=False)
    assert not portal.saved_opportunities()
    assert not portal.overview().runs


def test_compound_dashboard(dashboard: AppTest, monkeypatch: pytest.MonkeyPatch) -> None:
    token = uuid4().hex
    monkeypatch.setenv("REVIEWER_TOKEN", token)
    items = {i.tender.reference: i.tender for i in portal.catalogue()}
    portal.start("Prepare DEMO-01", uuid4())
    objective = (
        "Find passenger transport tenders in Gauteng and Limpopo that my business "
        "qualifies for. Evaluate the requirements and prepare an application for the most "
        "suitable opportunity."
    )
    dashboard.text_input[0].input(objective)
    dashboard.button[4].click().run()
    dashboard.run()
    assert not dashboard.exception
    assert not dashboard.error
    assert any("Selected DEMO-04" in t.value for t in dashboard.text)
    data = portal.overview()
    assert len(data.applications) == 2
    view = portal.inspect(data.runs[0])
    target = str(items["DEMO-04"].id)
    assert view.state["discovered"] == [target]
    assert view.state["selected"] == [target]
    assert view.state["completed"] == ["discover", "evaluate", "rank", "prepare"]
    assert view.state["prompt"]["reason"] == "application_review"
    dashboard.switch_page("pages/Activity.py").run()
    assert not dashboard.exception
    assert any("discover → evaluate → rank → prepare → review" in t.value for t in dashboard.text)
    finished = portal.respond(view, "approve", token)
    assert finished["status"] == "completed"
    assert finished["submissions"] == []
    no_match = portal.start(objective, uuid4())
    assert not no_match["drafts"]
    assert "No draft created" in no_match["selection_reason"]
