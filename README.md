# TenderPilot AI

A Python 3.12 portfolio project for South African tender management. The current milestone
includes a business profile editor, cited vector search and editable Word application packages.
The Streamlit workspace and LangGraph API support opportunity evaluation, draft preparation,
human approval, simulated submission and response follow-up. A separate worker monitors
the simulated inbox. The project will never submit a real tender.

## Discover and evaluate opportunities

Complete local setup below, run migration 010 with the migration command and save a
business profile. The default `TENDER_SOURCE=catalogue` keeps discovery offline.
Demo mode always uses its own fictional workspace. For live read-only discovery,
set the following in your private `.env` and restart Streamlit.

```dotenv
TENDERPILOT_DEMO=false
TENDER_SOURCE=treasury
DISCOVERY_DAYS=14
DISCOVERY_PAGES=3
```

Run `uv run python -m tenderpilot.discover` to import notices without an OpenAI key.
The command reports the distinct notice count, source errors and page limits. Repeating
an import retains the same tender IDs. A source selection affects new imports. It does
not delete previous catalogue entries. To use the agent, configure the chat model and
key as described below. Choose **Opportunities → Discover New Tenders** to refresh
and assess a bounded batch. Choose **Actions → Evaluate opportunity** for a specific
tender. Read the model's fit, relevance, blockers and citations in **Agent Activity →
View Details**. The Opportunities list retains its separate deterministic ranking.

### Find and prepare the best qualifying application

Enter this request on the dashboard in demo mode or with a configured live supervisor.

> Find passenger transport tenders in Gauteng and Limpopo that my business qualifies for. Evaluate the requirements and prepare an application for the most suitable opportunity.

The agent checks both provinces, skips tenders with existing applications and evaluates
the bounded candidate set. Only suitable, eligible matches can become a draft.
**Agent Activity → View Details** shows the planned stages, scope, completed steps
and selection reason. **Applications** holds the editable package. The workflow pauses
for human review. Approval completes this drafting request without submitting anything.
If no candidate qualifies, the dashboard explains the outcome and no draft is created.
To view matches without drafting, use just the first sentence.

### Public provider coverage

| Setting | Coverage |
| --- | --- |
| `treasury` | National Treasury's public [OCDS release API](https://ocds-api.etenders.gov.za/index.html), subject to its [publication policy](https://data.etenders.gov.za/Home/LearnMore) |
| `eskom` | Treasury notices with buyer names beginning with Eskom |
| `transnet` | Treasury notices with buyer names beginning with Transnet |

The provider filters run locally after pagination. A limited window can miss notices.
The [Eskom tendering guide](https://www.eskom.co.za/wp-content/uploads/2026/03/eTendering-External-User-Guide-Final.pdf#page=3)
and [Transnet procurement page](https://www.transnet.net/TransnetTenders) describe
issuer channels. Separate public listing APIs for these portals have not been verified.
There is no portal scraping, supplier login, CAPTCHA automation or live submission.

Blank status, zero value, missing location, sparse criteria and notices about award
or amendment activity can occur in the feed. Check the issuer's original notice, all
attachments, bid status and amendments before relying on a result. The default graph
evaluates notice fields, reviewed requirements and verified business evidence.
Attachment reading is an explicit tool operation. Incomplete or ambiguous evidence
needs human review. Model suggestions never create verified assessments.

For repeatable offline evaluation, run
`uv run pytest --no-cov tests/unit/test_discovery.py tests/unit/test_workflows.py`.
The [four-case dataset](tests/evaluations/opportunities.json) pairs fictional notices
with a passenger transport profile, simulated evidence and expected shortlist decisions.

## Local setup

Run commands from the repository root. Install uv and Docker with Compose v2 or newer.
The default tests run offline. Editing profiles requires the local database.

```sh
uv sync --locked
uv run pytest -q -rs
```

## Local PostgreSQL and pgvector

For a fresh checkout, create a private .env once. This shell example uses uuidgen and OpenSSL
to generate distinct administrator and application passwords without printing them.

```sh
(
  umask 077
  set -C
  sed -e "s/^BUSINESS_ID=$/BUSINESS_ID=$(uuidgen)/" -e "s/^POSTGRES_PASSWORD=$/POSTGRES_PASSWORD=$(openssl rand -hex 32)/" \
      -e "s/^DB_PASSWORD=$/DB_PASSWORD=$(openssl rand -hex 32)/" .env.example > .env
)
docker compose up -d --wait
uv run python -m tenderpilot.infrastructure.migrate
uv run streamlit run app/Home.py --server.address 127.0.0.1
```

Compose binds PostgreSQL 17 to loopback. Change DB_PORT in .env if 5432 is busy.
The host application reads DB_HOST, DB_PORT and DB_PASSWORD. Shell variables take precedence.
Only the database bootstrap needs POSTGRES_PASSWORD. Keep optional provider keys blank.

For an existing .env, add BUSINESS_ID with a fresh UUID from `uuidgen` once and run the
same migration command. Keep this UUID stable to reopen the same profile. Semantic indexing, search and live reasoning require an OpenAI key.

Stop Streamlit with Ctrl+C and run `docker compose down`. The named volume survives shutdown.
The role and vector extension are initialized only on an empty volume. Run the migration
command after pulling new SQL migrations, including on existing volumes.
Editing .env alone will not rotate existing role passwords. Preserve the original credentials
or rotate the roles in PostgreSQL as well. Use synthetic data locally.

## Launch the Streamlit workspace

After configuring the database above, run the following commands from the repository root.

```sh
uv sync --locked
docker compose up -d --wait
uv run python -m tenderpilot.infrastructure.migrate
uv run streamlit run app/Home.py --server.address 127.0.0.1
```

Open [the local workspace](http://127.0.0.1:8501). Use the sidebar to navigate. On
small screens, expand the sidebar using the upper-left control. Dates use Johannesburg
time. The optional response worker runs in another terminal.

### Offline model demo

Set `TENDERPILOT_DEMO=true` in the private .env. Keep BUSINESS_ID and the database
credentials configured. Restart Streamlit and any running monitor after changing
workspaces. The demo needs PostgreSQL and works without OpenAI. Its separate business
UUID is derived from BUSINESS_ID. The first visit seeds a fictional Gauteng passenger
transport business, four files and five opportunities. Later visits retain your edits.
Set the flag to false and restart to return to the original workspace.

For human decisions, generate a private local token with `openssl rand -hex 32`.
Store it securely and set REVIEWER_TOKEN in .env to that value. Enter the token
only in the password field for the decision. A blank value or fewer than 24 characters
disables human decisions. Never paste it into a prompt. This is a single local
reviewer credential. The other workspace pages have no sign-in. Bind to loopback
and use fictional data only.

Once an application exists, its tender leaves Opportunities, dashboard rankings and
agent discovery. Continue in **Applications → Documents** to review the current draft
or add supporting files during a pending review. New files require verification and a
fresh review of the updated version. Submitted tenders stay off the list. Withdrawal
allows a fresh application if the tender is still open.

Each dashboard tile opens its matching page. The eligibility and application tiles
open filtered views. Choose **Documents ready** and click a row to view the
image or extracted text and download the original revision. Select files on a page
to review them together. The three-dot menu holds revision, indexing and deletion
controls. Readiness is the percentage of current files that are verified, unexpired
and free of manual review flags. The missing categories panel is a general inventory.

1. On **Dashboard**, select the transport suggestion and click **Run agent**. Suggestions
   fill the editable prompt. The demo recognises the suggested intents and tender
   references using deterministic rules. Keep objectives free of sensitive details.
2. Edit **Business Profile** and inspect the separate missing and expired inventories
   in **Documents**. Upload several files together, preview them or save a replacement
   with the same file type. Replacements create revisions under the selected filename.
3. In **Opportunities**, select a tender and check **Requirements** and **Assessment**.
   **Potential** means further eligibility review is required. **Save Opportunity** bookmarks
   it for the business. Find bookmarks under **More Filters → Saved only**. Run migrations
   before launching to create the bookmark table. **Discover New Tenders** runs the existing
   catalogue discovery workflow. **Prepare Application** stops after draft review.
   Under **Actions**, **Prepare for simulated submission**
   opens the two-decision workflow. Both start new application threads.
4. In **Applications**, search by reference, issuer or title and select a row.
   Use **Checklist** for validation and **Documents** for the draft preview, evidence
   and ZIP. **Activity** shows simulated receipts and responses. Open **Review & Approve**
   to approve, revise or reject a pending version. For a simulation, approve the draft,
   then approve the separate simulated submission. Reject, revise or cancel instead if
   necessary. The system never signs documents or submits a real tender.
5. In **Agent Activity**, inspect the checkpoint and chronological timeline. DEMO-03
   illustrates missing assessments. In **Applications**, select DEMO-03 and open
   **Review requested information**. Compare **What the agent found** with **What's missing**.
   Use **View source** to inspect each linked file. A verified document still needs a
   requirement-specific assessment. If the evidence supports the requirement, select
   the file, cite a line or page and explain how it meets the requirement. Confirm
   your findings, enter the reviewer token and choose **Provide information**.
   The workflow rechecks the evidence and can pause again. Requested profile values
   update the company profile. New uploads go to **Documents** for independent verification.
   Use **Corrected records** for evidence already saved elsewhere. No correction approves a draft.
6. In **Notifications**, inject a sample response. Run
   `uv run python -m tenderpilot.monitor --once` in the same workspace. Refresh and
   review the source. Open the matching follow-up under **Agent Activity** to record
   local review. The worker never starts from a page render.

## Business profile

Use this local editor with synthetic data only. Anyone with access to the running app
can edit its configured company. The reviewer credential protects workflow decisions only.

1. Enter the registered name, registration number, address, province, contact person,
   email, telephone and industry. Trading name and website are optional.
2. Enter one item per line in lists. Add optional industry details as name=value lines
   such as `Accessible buses=2`. CIDB grading requires a registration number.
3. Leave unconfirmed statuses as Unknown. Compliance fields record self-reported data.
4. Use decimal ZAR amounts without currency symbols or grouping separators. Leave either
   bound empty for an open range. Save the profile to create it or update the current version.
   If another session changed it, copy your edits and reload before reapplying them.

## Supporting documents

Run the migration command above to apply `002_documents.sql`, including on an existing volume.
Save a business profile and open **Documents** in the Streamlit sidebar. Choose **Upload Documents**, then **Process upload**
to validate a file, extract text, classify it and save its metadata. Try the fictional files
in [samples](samples) before enabling embeddings.

| Sample | Expected result |
| --- | --- |
| profile.txt | Company profile with a fleet description |
| insurance.txt | Insurance certificate with an expired date |
| review.txt | Suspicious instruction quarantined for manual review |

Supported inputs are PDF, DOCX, UTF-8 TXT and single-frame JPEG, PNG, WebP, BMP or TIFF.
The default file limit is 10 MiB. An identical byte sequence returns the existing record
within this company, even if renamed. Different bytes under the same filename create a
revision and archive the previous one. Search covers the current revision only. Confirm
deletion for each revision separately. Deleting a revision does not restore an older one.
Documents referenced by eligibility assessments cannot be deleted.

### Optional indexing and OCR

Copy any missing settings from .env.example into your private .env. Restart Streamlit after
changes. The DOCUMENTS JSON value uses character counts for chunking and bytes for uploads.

```dotenv
ENABLE_EMBEDDINGS=false
ENABLE_OCR=false
DOCUMENTS={"chunk_size":900,"chunk_overlap":120,"max_bytes":10485760}
```

- To enable semantic search, set OPENAI_API_KEY privately and ENABLE_EMBEDDINGS=true.
  This sends extracted text and queries to OpenAI and can incur costs. Keep LangSmith
  tracing off. Use **Re-index** on pending files, then search for "How many buses are
  accessible?" and check the excerpt and source. No chat model is required.
- For scanned PDFs and images, install the local Tesseract executable with English data
  (on macOS, `brew install tesseract`), make it available on PATH, set ENABLE_OCR=true,
  restart and re-index. No OCR service receives files.
- Pending means indexing is disabled. Retry failed indexing after checking provider access.
  Manual review means extraction or a safety check failed. Inspect the source independently
  and correct or replace it. The app never treats an uploaded file as proof of compliance.

Originals and chunks share the private local PostgreSQL volume. The local app has no login
or application-level encryption. Use synthetic files and keep backups and database access
private. Tests exercise the OpenAI adapter with a mock and pgvector with deterministic
embeddings. They require no external model calls.

## Prepare and download an application

Run `uv sync --locked` and `uv run python -m tenderpilot.infrastructure.migrate` before
starting Streamlit. Migration 004 creates company-scoped version and archive storage.
Select an existing tender in **Opportunities**. Outside demo mode, configure live
reasoning in your private .env and restart Streamlit.

| Setting | Purpose |
| --- | --- |
| OPENAI_API_KEY | Private key for live provider calls |
| TENDERPILOT_CHAT_MODEL | A model available to your account with structured tool calling |
| ENABLE_EMBEDDINGS | Set to true for pgvector retrieval. Index the relevant documents first. |
| MAX_DRAFT_REVISIONS | Additional attempts after the initial draft, from 0 to 5. Default 2. |

**Prepare application** starts a new workflow. Processing can send the objective, business
capabilities, requirements and selected evidence excerpts to OpenAI. Use synthetic data.
With embeddings disabled, the draft can still cite existing assessment references and
explicitly requested profile fields. Semantic retrieval requires embeddings.

Drafting requires reviewed requirements, current evidence and recorded assessments.
Importing a notice or uploading a document cannot certify compliance. See the
[synthetic end-to-end example](tests/integration/test_application_package.py) for record setup.

Choose a saved version under **Validation history** to review each requirement and download
the ZIP. Reading an existing draft requires database access only. Each archive contains
an editable cover letter, capability statement, response document, preparation checklist,
validation.json and any required, verified attachments available for that version.

A draft can be downloaded while incomplete. Bracketed placeholders specify what is missing
and where to check. Mandatory gaps suspend the workflow before approval. Optional gaps
remain visible for review. Use **Applications** or the authenticated Python resume
API after correcting source records. Revisions
from that workflow retain the same application ID. Editing a downloaded Word file does
not change the stored version or its approval.

## Orchestration API

Run the migration command above before using PostgreSQL checkpoints. The workflow API
is available to Python callers. Streamlit uses the same service for draft preparation.
The example uses a configured chat model and a read-only host that denies all approvals.

```python
import os
from uuid import uuid4
from tenderpilot.bootstrap import orchestration

workflow_id = uuid4()
with orchestration(
    os.environ["TENDERPILOT_CHAT_MODEL"], authorize=lambda owner, actor: False
) as api:
    result = api.start("Find suitable transport tenders", workflow_id=workflow_id)
    print(result["status"], result["selected"])
```

Set TENDERPILOT_CHAT_MODEL in the shell and OPENAI_API_KEY in the private .env file.
Live reasoning sends the objective and selected business and tender fields to OpenAI.
The chat model can run independently of ENABLE_EMBEDDINGS. Save a profile first. Discovery defaults to the saved catalogue. The public feed is opt-in.

Use `api.start("Evaluate this tender", tender_id=...)` or
`api.start("Prepare an application", tender_id=...)` with a UUID from that company.
Use `api.recover(workflow_id)` after a restart. A paused application can also be
located through `api.resume_application(application_id)`. A trusted authenticated
host is required for human decisions. See the [graph and approval contract](docs/ARCHITECTURE.md#langgraph-orchestration)
and [PostgreSQL recovery example](tests/integration/test_workflow_recovery.py).
To override the revision limit in Python, pass `limits=Limits(revisions=1)` to start
using `Limits` from tenderpilot.agents.contracts. The result contains version_id, ready
and missing for generated drafts. Call `tenderpilot.bootstrap.download_package(version_id)`
with a UUID in the same configured workspace to get the exact archive. The scripted
reasoning fixtures exercise these paths without an API key.

### Human decisions and recovery

Apply migrations through 008 with `uv run python -m tenderpilot.infrastructure.migrate`.
Use a trusted host with a real authorisation callback. A prepared package pauses for
review. Simulation also requires `allow_simulation=True` at start and a second,
explicit submission decision. No network submission is possible.

Render `state["__interrupt__"][0].value` for the human. Keep the interrupt, request
ID and digest they actually saw. Pass their choice and authenticated identity back
to the same business workflow. Never automatically approve a new prompt.

```python
from uuid import UUID
from tenderpilot.agents.workflows import Reply


def answer(api, displayed_interrupt, actor_id, choice, information_ids=()):
    prompt = displayed_interrupt.value
    reply = Reply(
        interrupt_id=displayed_interrupt.id,
        request_id=UUID(prompt["request_id"]),
        digest=prompt["digest"],
        decision=choice,
        information_ids=information_ids,
    )
    return api.recover(UUID(prompt["workflow_id"]), actor=actor_id, reply=reply)
```

Only offer the displayed `available_decisions`. For `provide_information`, first
save corrected records and supply their UUIDs. Use `revise` to regenerate after
changes. Both repeat evidence checks. A `retry` after a tool failure resumes the
original plan. A rejected or cancelled application stops. After restart call
`api.recover(workflow_id)` without a reply to inspect the current state.

### Failure demonstrations

Import `Scenario` from `tenderpilot.agents.workflows`. Pass a tuple such as
`scenarios=(Scenario.SOURCE_TIMEOUT,)` to `api.start` with fictional data.
Scenarios are disabled by default and recorded per thread.

| Scenario | How to exercise it |
| --- | --- |
| SOURCE_TIMEOUT | Find opportunities with open catalogue entries to see local fallback. |
| EXTRACTION_FAILURE | Prepare an application to inject an unreadable evidence alert at evaluation. |
| MISSING_COMPLIANCE | Prepare an application to pause for a missing document. The demo leaves real records unchanged. |
| INVALID_OUTPUT | The first supervisor decision fails schema validation. Inspect the failure and retry. |
| RESTART | Catch DemoRestartError after the first pause. Reopen the service and recover the workflow UUID in the exception's first argument. |
| SUBMISSION_TIMEOUT | Approve a simulation to lose the acknowledgement after commit and reconcile the receipt. |
| DUPLICATE_SUBMISSION | Approve a simulation to replay the operation with the same key. Only one receipt is stored. |

See the [recovery diagrams](docs/ARCHITECTURE.md#interruption) and the
[PostgreSQL crash test](tests/integration/test_workflow_recovery.py).

## Simulated submissions and response monitoring

Apply migration 007 and start the worker in its own terminal from the repository root.

```sh
uv run python -m tenderpilot.infrastructure.migrate
uv run python -m tenderpilot.monitor
```

Each worker monitors the company identified by BUSINESS_ID. It checks immediately and
then every 30 seconds by default. Set RESPONSE_POLL_SECONDS to change the interval.
Stop it with Ctrl+C. Events and pending reviews survive a restart. Streamlit can be closed.

### Demonstrate the lifecycle

1. Discover suitable tenders with `api.start("Find suitable transport tenders")`.
   Select a tender from the scoped shortlist. A potential fit may still need evidence.
2. Start a separate thread with `api.start("Simulate an application", tender_id=target,
   allow_simulation=True)`. Supply a UUID for target. Correct missing evidence and have
   an authorised person review the draft and separately approve that exact submission.
3. The service stores one SIM receipt for the approved version. Open **Notifications**
   in Streamlit and expand **Inject a simulated response**. Select a receipt and a
   sample notice, or enter fictional text.
4. Click **Add to simulated inbox**. To process immediately without waiting for a scheduled
   poll, run `uv run python -m tenderpilot.monitor --once`. Refresh notifications to see
   the source, extracted actions, dates, recommendations and review status.
5. The acknowledgement sample finishes automatically. Additional information requests,
   shortlisting, clarification meetings, awards, unsuccessful outcomes and all custom
   notices require local review. No review accepts terms, agrees to pricing or sends a reply.

For a repeatable demonstration without credentials for an LLM or a preloaded business,
use the disposable database block below and replace its pytest command with
`RUN_DB_TESTS=1 uv run pytest -q --no-cov tests/integration/test_response_lifecycle.py`.
This test exercises discovery through review using a fictional transport company,
scripted test decisions, all six sample notices, duplicate delivery, worker recovery
and the Streamlit injection control.

### Custom notices and review

Sample notices use deterministic templates. Demo mode keeps custom messages local
for human review. Outside demo mode, to classify free-form simulation messages
with OpenAI, set RESPONSE_CHAT_MODEL and OPENAI_API_KEY in the worker environment.
This sends the simulated message to OpenAI. Only use synthetic data. Without a configured
model, custom notices go to manual review. The full message remains available alongside
the extractive summary. Dates and deadlines are quoted as supplied by the source.

For programmatic injection, call `SimulatedInbox(settings, business_id).inject(
submission_id, message, event_id=event_id)` from `tenderpilot.infrastructure.inbox`.
Use UUIDs. Reuse the same event ID for redelivery. Different content under that ID
is rejected. Separate button clicks in the demo create distinct events.

A trusted authenticated host can inspect and resume a follow-up using its event UUID.
Only pass the interrupt ID shown to that reviewer for that event.

```python
from tenderpilot.monitor import follow_ups


def inspect_notice(settings, business_id, event_id):
    with follow_ups(settings, business_id) as worker:
        return worker.process(event_id)


def record_review(settings, business_id, event_id, actor_id, displayed_id, authorize):
    with follow_ups(settings, business_id, authorize=authorize) as worker:
        return worker.process(event_id, actor=actor_id, interrupt_id=displayed_id)
```

The host supplies DatabaseSettings and a membership check for the authenticated actor.
Agent Activity uses the configured local reviewer credential to close follow-ups.

## Development

The integration suite migrates its target database and commits synthetic form submissions.
Use a disposable database. With Docker running, this example uses a separate project and port.

```sh
(
  set -e
  export COMPOSE_PROJECT_NAME="tenderpilot-test-$$" DB_PORT=55438 DB_HOST=127.0.0.1
  export DB_PASSWORD="$(openssl rand -hex 32)" POSTGRES_PASSWORD="$(openssl rand -hex 32)"
  trap 'docker compose down -v' EXIT
  docker compose up -d --wait
  RUN_DB_TESTS=1 uv run pytest -q -rs
)
```

Fictional Gauteng passenger transport and Eastern Cape office supply fixtures live in
`tests/conftest.py`. These are never loaded into the editor automatically.

```sh
uv run ruff format --check .
uv run ruff check .
uv run ty check
```

See [architecture](docs/ARCHITECTURE.md) for the planned workflow and [engineering
guidance](AGENTS.md) for safety rules. Keep local staging files under data/uploads and generated
packages under data/packages. Both paths are ignored by Git.

## Observability and evaluation

Apply migration 011 before collecting workflow counters. The report is scoped to the
current workspace, including its demo setting. No cloud account is needed.

```sh
uv run --locked python -m tenderpilot.infrastructure.migrate
uv run --locked python -m tenderpilot.metrics
```

The JSON report covers completion, duration, logical tool success, recovery, retries,
human escalation, prevented duplicate submissions and known chat usage. Rates are
fractions. Empty denominators and unavailable costs produce null. Historical workflows
retain their original events. New usage counters begin after migration.

LangSmith export defaults to off. Only enable it in a workspace approved for sharing
operational metadata. Use a private `.env` with `LANGSMITH_TRACING=true`, a valid
`LANGSMITH_API_KEY` and a non-sensitive `LANGSMITH_PROJECT`. Restart the app and
monitor after changes. Missing credentials disable export. Graph state, prompts, model
outputs, filenames, business IDs, evidence and exception messages are excluded.
Raw framework tracing stays disabled. Keep other automatic tracing integrations off.

Set `LLM_PRICES` to a JSON object mapping exact model names from usage metadata
to verified `input_usd` and `output_usd` numbers per million tokens. Leave it at
`{}` when pricing is unknown. Estimates cover supported chat calls only.

### Reproduce the checks

```sh
uv run --locked ruff format --check .
uv run --locked ruff check .
uv run --locked ty check
uv run --locked pytest -q -rs
uv run --locked pytest tests/evaluations -q -s --no-cov
```

The [CI workflow](.github/workflows/ci.yml) creates a disposable Compose database,
runs migrations and enables `RUN_DB_TESTS=1` for integration and end-to-end checks.
Use an isolated database for this mode. Tests write synthetic rows and exercise
migration failure paths. No remote LLM, procurement feed or LangSmith account is
required. The separate command below sends three synthetic prompts to the configured
OpenAI model and can incur charges. It runs outside CI.

```sh
LANGSMITH_TRACING=false uv run --locked python -m evaluations.live --live
```

See the [evaluation methodology and measured results](docs/EVALUATION.md) and
[observability architecture](docs/ARCHITECTURE.md#observability-and-evaluation).
