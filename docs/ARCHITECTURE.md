# TenderPilot AI architecture

## Current boundary

The Streamlit editor uses an application service and a company-scoped repository. The database adapter validates local settings
and opens a Psycopg connection on demand. Compose provisions PostgreSQL 17, pgvector and
a non-superuser role with its own schema. The migration command initializes domain and LangGraph checkpoint tables.
The Streamlit Applications page calls a Python service boundary. OpenAI reasoning and embedding
calls require explicit configuration. The optional APScheduler worker runs independently of Streamlit. Live public discovery is opt-in.

| Location | Responsibility |
| --- | --- |
| app/ | Render application views and collect decisions |
| src/tenderpilot/domain/ | Deterministic eligibility rules, evidence and approval invariants |
| src/tenderpilot/application/ | Use cases, typed service interfaces and event handling |
| src/tenderpilot/agents/ | Document tools, routing policy, reasoning contracts and graph execution |
| src/tenderpilot/infrastructure/ | Persistence, retrieval, provider and scheduling adapters |
| infra/postgres/ | First-volume database initialization |
| tests/unit/ and tests/integration/ | Offline checks and opt-in database tests |

## Streamlit presentation and service boundary

[Streamlit navigation](https://docs.streamlit.io/develop/api-reference/navigation/st.navigation)
in `app/Home.py` registers seven views and renders a persistent sidebar. Shared styling
lives in `app/theme.css` and `.streamlit/config.toml`. `app/ui.py` handles display,
form events, error messages and explicit user actions. `portal.py` composes scoped
queries, archive previews, authentication and workflow commands. The views have no
LangGraph imports or SQL. The response scheduler is a separate process.

Migration 009 stores saved opportunities by business and tender in a separate table.
Saving or removing a bookmark leaves evidence versions and approvals unchanged.
The Opportunities page filters the available catalogue before showing saved records.
Recommendations reflect recorded eligibility checks. Missing estimates remain unspecified.

```mermaid
flowchart LR
    UI[Streamlit pages] -->|Render| Read[Company read models]
    UI -->|Save or upload| Services[Profile and document services]
    UI -->|Explicit request| Commands[Portal commands]
    Commands -->|Authenticated decision| Graph[Workflow or response follow-up]
    Commands -->|Start| Graph
    Graph -->|Configured provider| Chat[OpenAI or offline demo]
    Graph --> DB[(PostgreSQL)]
    Read -->|Snapshot and records| DB
    Services --> DB
    Worker[Independent response worker] --> DB
```

Opening a page reads current records. Workflow inspection uses get_state without
invocation. Session state holds UI context such as a form snapshot, the latest
workflow ID and flash messages. The database owns execution state. Only explicit
button events start work. The decision form disables Enter submission and keys
actions by interrupt. The workflow service revalidates the actor, request and
archive binding and serialises resumption. Old versions can only be downloaded.
The same token resolves to a stable reviewer ID for the configured business.
The server compares the credential locally and passes only the actor ID to the
workflow. Shared deployments require user authentication and membership controls.

### Dashboard measures

- Completion counts 16 profile indicators, including company identity and contact
  details, industry, services or products, geography, capacity, CSD, known compliance
  statuses and preferences. A completed field makes no claim of compliance.
- Ready documents are current verified revisions outside manual review with no
  known past expiry. Missing categories are an advisory inventory. Expired files
  appear separately. Preview displays an image or up to 12,000 extracted characters.
- Discovery counts scoped catalogue rows. Eligibility is recalculated from opening
  status, deadline, assessments and evidence. Unknown requirements need review.
  Package preparation performs additional attachment and completeness checks.
- Migration 008 adds optional tender industry metadata. Relevance gives 60 points
  for matching business or preferred industry, 25 for home or preferred province
  and 15 for shared service and title terms. Missing industry or profile leaves
  a tender unscored. Ties favour earlier closing. The ranked preparation workflow uses this
  score when the evaluator supplies no relevance score. Scores never grant eligibility.
- Pending approvals count outstanding review and submission gates on interrupted
  threads. Submitted counts simulated receipts. Recent activity uses persisted
  event summaries, durations and retry metadata.

### Fictional workspace

TENDERPILOT_DEMO derives a separate UUID from BUSINESS_ID. A transaction-scoped
advisory lock and the existing profile prevent repeated seeding. The demo creates
synthetic source notices, documents and assessments. Its reasoning adapter exercises
the same allowlists, checkpoints, validation, reviewer gates and idempotency checks.
The demo UI bypasses live chat and embeddings. The monitor skips external classification.
No supplier or tender details are fetched from procurement websites.

## Domain and persistence today

The composition root in `bootstrap.py` reads BUSINESS_ID from trusted local configuration
and opens a transaction per load or save. The Streamlit form holds a snapshot in session
state. The application service validates a BusinessProfile and saves its BusinessCapability
and TenderPreferences together. Optional industry fields are named strings. Province and
status enums, timezone-aware timestamps, UUIDs and decimal ZAR ranges are validated in
Pydantic. The models have no UI, database or graph imports. Self-reported compliance
requires later verification against evidence.

| Record | Relationship |
| --- | --- |
| BusinessProfile | Owns one embedded BusinessCapability with its own ID and revision, plus preferences |
| SupportingDocument | Company-owned storage reference and verification metadata |
| TenderOpportunity | Company-scoped snapshot of a source listing |
| TenderRequirement | One opportunity and source locator |
| EligibilityAssessment | One requirement and optional document citation |
| TenderApplication | One opportunity and current package version |
| ApplicationVersion | Immutable report, input fingerprint and digest for one archived ZIP |
| ApprovalRequest | One application, package version and digest |
| AgentExecution | Workflow thread and optional application |
| AgentEvent | One execution |
| HumanRequest | Workflow, optional tender and version, reason, evidence IDs, permitted decisions and recorded actor |
| SubmissionOperation | Deterministic operation ID, application, exact version, approved snapshot and reconciliation status |
| SubmissionRecord | Approved request for the same application, version and digest |
| InboxEvent | Unique simulation event UUID, scoped receipt, source notice and processing timestamp |
| TenderResponse | One event, receipt, application, originating workflow and child follow-up |
| Notification | One classified response and optional local review identity and timestamp |

The application Repository protocol supports scoped reads, insertion and optimistic updates.
The Psycopg adapter stores each aggregate in its own table as JSONB. PostgreSQL
[generated columns](https://www.postgresql.org/docs/17/ddl-generated-columns.html) expose IDs
and relationship keys. Composite foreign keys reject cross-company links. Reads always
include the configured owner. This local boundary assumes trusted configuration and a
single user. Add authenticated membership checks and database access policies before
shared deployment.

Updates compare the loaded version and creation time, then conditionally replace the
unchanged payload and increment its version. A conflicting update or insert raises
WriteConflictError. Events, approval snapshots, receipts and responses are append-only
through the repository. A receipt must match an approved snapshot and current application
version. A unique constraint prevents duplicate receipts per application version.
The Applications page exposes separate review and simulated approval gates.
Targeted workflow starts and resumptions take a PostgreSQL advisory lock scoped to
the business and tender in addition to the workflow lock. A non-withdrawn application
blocks new starts and excludes its tender from discovery and dashboard ranking.
The preparation node repeats the check before creating an application so a delayed
workflow cannot open another draft. Revisions use the existing application ID.
Applications reads the full catalogue to retain tender metadata and history.
A single reviewer token is suitable only for the local portfolio demonstration.

Run `uv run python -m tenderpilot.infrastructure.migrate` from the repository root.
The runner serializes migrations with an advisory transaction lock, applies numbered SQL
files from `src/tenderpilot/infrastructure/migrations` in filename order and records checksums
in schema_migrations. Never edit applied files. Add a new numbered migration for changes,
including JSON payload backfills when the stored model changes. Failures roll back the batch.

## Document management and retrieval

The composition root binds a Library to one configured business, an extraction adapter,
a DocumentStore and optional LangChain embeddings. Each Streamlit operation uses one
PostgreSQL transaction. The application does not accept a business selector from retrieved
text or from agent arguments.

1. Validate the filename, byte size and content type. Inspect DOCX archive structure and
   expansion bounds, check image dimensions and reject unsupported formats. A company row
   lock serializes uploads. A scoped SHA-256 index detects duplicates. A case-insensitive
   filename groups revisions, each with a new UUID. The record version tracks edits within
   a revision. PostgreSQL stores original bytes in document_files without filesystem paths.
2. PyMuPDF extracts text per PDF page. An injected OCR callable handles textless pages
   and standalone images. The local Tesseract adapter reads PNG via stdin with a timeout.
   python-docx reads paragraphs and table cells. TXT uses UTF-8. Non-PDF page numbers
   are null. Empty pages, extraction errors, contradictory dates and detected injection
   patterns lead to manual review without searchable chunks.
3. The earliest recognized phrase selects registration, tax, B-BBEE, CSD, profile,
   insurance, operating licence, financial statements, project reference or pricing.
   Unmatched files become Other. Labelled dates support year-first, day-first and English
   month names. Missing or ambiguous dates stay unknown. The expiry comparison uses
   Africa/Johannesburg and treats the printed expiry date as inclusive. Processing status
   is separate from verification status. No code here grants verified status.
4. [LangChain recursive splitting](https://docs.langchain.com/oss/python/integrations/splitters/recursive_text_splitter)
   runs per page. [OpenAIEmbeddings](https://docs.langchain.com/oss/python/integrations/embeddings/openai)
   uses text-embedding-3-small with 1,536 dimensions. Re-indexing checks the original hash
   and replaces the current chunks transactionally. A provider failure marks index_failed
   and removes stale results. Changing embedding models requires rebuilding the index.
5. document_chunks links each vector, passage, ordinal and page to a company and document.
   Exact pgvector cosine ranking filters by company, current revision and indexed state.
   Citations carry the UUID, filename, revision, page when available, chunk ordinal, score
   and extracted expiry. Expired evidence remains searchable for historical review.
   Deletion cascades to originals and chunks. Assessment references block deletion.

### Agent boundary

Build [LangChain tools](https://docs.langchain.com/oss/python/langchain/tools) with
`document_tools(library)` inside the `document_library()` context. Keep the connection
open for the duration of the calls.

| Tool | Inputs and result |
| --- | --- |
| list_business_documents | All scoped metadata, including superseded revisions |
| get_document_metadata | Document UUID to extracted metadata and processing state |
| check_document_expiry | Document UUID to extracted date and calendar comparison |
| find_missing_documents | Required categories to categories absent from current uploads |
| search_business_documents | Query and optional limit to ranked, cited passages |
| retrieve_business_information | Question and optional limit to cited evidence for a downstream answer |

Tools are read-only. All strings from files, including filenames, remain untrusted.
The UI renders excerpts as plain text. Suspicious phrase matching is a heuristic.
No extracted instructions are executed, inserted into system prompts or used to authorize
actions. Downstream agents must validate claims against citations and keep tool permissions
independent of text. Do not enable raw tool tracing. Category presence and similarity
scores cannot establish eligibility.

The local implementation processes synchronously, including embedding while an upload
transaction is open. Before shared use, isolate parsers in resource-limited workers,
add malware scanning, encryption and authenticated access, and move long-running work
outside database locks with durable job tracking.

## LangGraph orchestration

### Component relationships

```mermaid
flowchart LR
    Host[Trusted Python host] --> API[Workflows]
    Host --> Auth[Actor authorization callback]
    API --> Auth
    API --> G[Compiled StateGraph]
    G --> Supervisor[Supervisor]
    G --> Eval[Opportunity evaluation worker]
    G --> Prep[Document preparation worker]
    Supervisor --> Model[Structured reasoning interface]
    Eval --> Model
    Prep --> Model
    Model --> Chat[LangChain ChatOpenAI]
    G --> Ops[Deterministic operations]
    Ops --> Auth
    Ops --> Repo[Company-scoped repository]
    Repo --> DB[(PostgreSQL domain records and events)]
    G --> Saver[PostgresSaver]
    Saver --> CP[(PostgreSQL checkpoints)]
```

`bootstrap.orchestration(model, authorize)` binds trusted workspace settings, an explicit
chat model and an authorization callback. Tests inject a scripted Reasoning provider.
The three reasoning operations use LangChain structured function calling with separate
schemas. The supervisor sees the objective, current plan, progress, resource limits, worker
results and allowed actions. Evaluation sees just the objective, capability fields, tender
title, province and requirement descriptions. Preparation and critique see requirement descriptions, selected evidence,
attachment references, prior responses and corrective feedback. These requests can disclose business information
to the configured provider. Use fictional data. Automatic framework tracing is disabled during graph calls.

### Implemented graph

```mermaid
flowchart TD
    Start([START]) --> S[Supervisor and route policy]
    S -->|discover| D[Optional OCDS refresh and catalogue search]
    S -->|documents| C[Document inventory tool]
    S -->|evaluate via Send| E
    subgraph E[Parallel evaluation subgraphs]
        W[Assess evidence and capability fit] --> L[Apply shortlist policy]
    end
    S -->|all ranked candidates evaluated| K[Rank eligible matches]
    K -->|one target or no match| J
    S -->|prepare| P[Draft and review subgraph]
    S -->|input, approval or decision failure| R[Persist human request]
    R --> H[Human interrupt]
    H -->|Command retry or approved| S
    H -->|Command cancel or reject| T[Persist terminal status]
    S -->|submit| A[Check approval and record simulation]
    S -->|monitor| M[Read simulated responses]
    D --> J[Reduce results and check failures]
    C --> J
    E --> J
    P --> J
    J -->|draft review, missing information or tool failure| R
    A --> J
    M --> J
    J -->|success| S
    J -->|permission denied| T
    S -->|finish, stop or invalid route| T
    T --> End([END])
```

Every supervisor turn produces a goal, remaining plan, next action, optional candidate
IDs, category selection and a short decision label. The first valid goal is fixed.
`policy.py` checks the plan vocabulary for that goal and validates the immediate action
against the actual state. Only that action runs. The supervisor revisits the plan after
each result. A model cannot set scope, grant simulation permission, choose a reviewer
or import arbitrary tools. Invalid structured output pauses execution for investigation. An unauthorised route is blocked.

| Objective | Available paths and constraints |
| --- | --- |
| Find suitable transport tenders | Refresh configured sources and search the open catalogue. Evaluate a subset or the next batch. After a match, finish early or inspect remaining IDs. |
| Evaluate a specific tender | Supply a scoped tender UUID. Skip discovery. Pause for ambiguous fit or unresolved eligibility. |
| Identify missing compliance documents | Compare requested categories to current uploads. An empty category selection checks the general inventory. Missing categories are advisory. |
| Prepare an application | Check inventory first or evaluate first. Save each draft. Interrupt on mandatory gaps before approval. |
| Simulate an application | Requires a target, explicit host opt-in and approved digest. Monitor the simulated receipt once. |
| Resume an existing application | Resolve its stored thread with resume_application and continue the original objective. |

Discovery restricts results to open TenderOpportunity rows in the current business catalogue. The workflow uses typed
LangChain tools for open listings and category inventory. Inventory excludes expired,
rejected, superseded and review-only records. A shortlist can include a potential fit
pending evidence review. Confirmed mandatory ineligibility and closed tenders cannot
advance. The workflow reads persisted requirement assessments and never promotes a
model judgment or document upload to verified status.

### Compound objectives

The portal passes the objective to Workflows. A supplied target or a single exact
catalogue reference supports direct evaluation and preparation. More than one
reference requires clarification. For compound requests, application/objectives.py
captures a structured search scope before the first supervisor turn. The checkpoint
stores that scope and the overall execution plan alongside the supervisor's remaining
plan. The offline and live supervisors share the same policy. Ranked drafting must
be authorised by the interpreted objective and cannot enter submission or monitoring.

1. Discovery filters open, unapplied notices before limiting the batch. Named
   provinces are alternatives. Missing province metadata cannot satisfy a province
   filter. The parser recognises South African province names, explicit day windows,
   qualification phrases and a limited industry vocabulary. Passenger transport
   requires passenger or service context such as staff, learners or shuttles.
2. LangGraph evaluates matching IDs in parallel batches. Ranking stays unavailable
   while any discovered ID lacks an assessment. Discovery reserves calls for ranking
   and drafting. The selection summary reports the assessed and matching counts.
3. The ranking node excludes unsuitable, unverified, ineligible, changed and already
   occupied opportunities. It orders the remaining rows by descending relevance,
   then closing time, reference and ID. A missing model score uses the dashboard
   relevance calculation. Unscored rows sort last. The winning ID becomes the
   checkpointed application target. No winner means a reason and a safe finish.
4. The worker takes the same per-tender lock used for explicit preparation and
   checks current eligibility again before the first draft. Subsequent revisions
   stay bound to that target. Human review ends the drafting request. A separate
   authorised simulation workflow remains necessary for any simulated submission.

The scope is the current filtered catalogue and configured evaluation budget. The
workflow cannot guarantee coverage of notices outside the provider window. Compound
intent recognition uses explicit English patterns. Unsupported paraphrases and
geographic exclusions can require a more specific prompt.

### Discovery and evaluation

```mermaid
flowchart LR
    D[Discovery node] -->|opt in| S[TenderSource pages]
    S --> T[Treasury OCDS]
    S --> E[Eskom buyer filter]
    S --> X[Transnet buyer filter]
    E --> T
    X --> T
    F[Synthetic fixtures] --> N[Scoped deduplication]
    T --> N
    N --> P[(PostgreSQL catalogue)]
    D --> P
    P -->|open and unapplied| W[Parallel evaluation workers]
    B[Profile and verified documents] --> W
    W --> C[Check evidence references and hard constraints]
    C --> J[Join assessments]
    J --> H[Review or shortlist]
```

The application port in `application/discovery.py` accepts multiple providers. The
workspace selects one view per refresh because all three live adapters share Treasury's
[documented API](https://ocds-api.etenders.gov.za/swagger/v1/swagger.json).
`Workspace.refresh` requests the Johannesburg lookback window, 50 releases per page,
up to the configured page count. Pagination increments PageNumber against the fixed
endpoint. The next link indicates continuation only. HTTP reads have a 10-second
inactivity timeout, an 8 MB cap and disabled redirects. Malformed rows are counted
as a source warning. Access denial stops that provider. Timeouts preserve previous
pages and can fall back to saved rows. Fixtures require explicit injection.

Migration 010 extends the opportunity payload and backfills defaults for optimistic
updates. A UUID derived from the business, canonical buyer and reference collapses
overlapping views. Newer release dates update the original ID. At equal dates an
inactive status takes precedence. Changes advance the version used in approval
digests. Review older requirements again after an imported amendment. A changed
buyer name or reference may need manual reconciliation.

In the sampled feed, tender.title carries the reference and tender.description carries
the scope. The first line supplies a short display title. The tender period supplies
publication and closing times. Only positive ZAR amounts populate estimated value.
Explicit delivery addresses supply location. The source link points to the release by
OCID. Blank statuses enter discovery as candidates. Published criteria and explicitly
labelled mandatory or optional lines remain separate from reviewed TenderRequirement
rows. Source text is untrusted. Model output cannot write requirements or assessments.

`agents/tender_tools.py` exposes six LangChain tools bound to one repository and owner.
Use `tender_tools(repo, owner, brain, TreasuryDocuments())` to enable public attachment
reads. Omit the last argument to disable outbound file requests.

| Tool | Authority and result |
| --- | --- |
| search_tenders | Search the refreshed open catalogue by title, issuer or reference |
| get_tender_details | Read one scoped notice and its reviewed requirement citations |
| download_tender_documents | Select a stored URL by index and return bounded untrusted page text |
| extract_tender_requirements | Extract exact quotes and obligation classifications with source keys |
| get_business_profile | Read relevant profile fields without contact information |
| evaluate_tender_eligibility | Return the same policy-checked assessment used by the graph |

The attachment reader accepts only the public HTTPS www.etenders.gov.za home/Download
route with a constrained blob identifier for PDF, DOCX or TXT. It rebuilds the query,
validates the file and reads at most eight pages of 4,000 characters each into the tool.
Extraction and evaluation accept an optional attachment index. Missing text requires
manual inspection. Keep raw tracing disabled and discard raw tool outputs after use.

The worker supplies selected profile fields, current document categories, reviewed
evidence IDs and up to five filtered retrieval excerpts when embeddings are enabled.
Structured outputs select capability and document keys and quote criteria verbatim.
Unknown references or fabricated quotes fail closed. Checkpoints hold source offsets,
IDs, scores and short summaries. A closed notice or confirmed mandatory failure is
ineligible before a model call. Unknown scope or uncertain fit requires more information.
Outstanding checks with identifiable criteria yield potentially eligible. Eligible
requires supported mandatory checks. Only suitable eligible or potential matches
can be shortlisted. Unreviewed new obligations interrupt preparation. Submission
retains its independent validation, version checks and human approval gates.

### Preparation and evaluator-optimizer subgraph

```mermaid
flowchart TD
    R[Load company, tender and requirements] --> B[Resolve evidence and retrieve scoped chunks]
    B --> G[Generate grounded responses]
    G --> Q[Qualitative assessment by requirement]
    Q --> V[Check fields, deadline, attachments and citations]
    V --> W[Render and verify Word files and ZIP]
    W --> P[Store immutable version and validation report]
    P --> D{Evidence for revision and budget left?}
    D -->|Yes| O[Reselect sources for deficient responses]
    O --> Q
    D -->|No| M{Mandatory checks clear?}
    M -->|No| H[Interrupt for human input]
    H -->|Authorised retry after corrections| R
    M -->|Yes| S[Pause for application review]
```

Preparation runs only for a selected, open tender with a suitable fit. An empty
requirement set or uncertain fit requires input before drafting. Confirmed mandatory
ineligibility stops preparation. For known requirements the agent can create an
incomplete, downloadable draft with explicit placeholders.

**Evidence selection.** TenderRequirement stores required_fields, required_attachments,
supporting_document_ids and optional requires_signed_form and signed_form_id. Explicit
categories take precedence. A narrow phrase matcher recognises direct attachment
requests for known categories. Ambiguous language requires human interpretation.
A signed form must be explicitly linked and independently verified. The system cannot
authenticate signatures. Only requested, linked originals with a matching content hash
are included. The checklist maps safe archive filenames back to original document IDs.

With embeddings enabled, the repository embeds each linked requirement and ranks at most
five chunks within its company and linked document IDs. The agent discards mismatched
revisions, unverified, expired, rejected, superseded or suspicious sources. The drafting
model orders requirement IDs and selects source keys. Responses are assembled from exact
source excerpts, verified references and requested profile fields. Invented keys are
rejected. Cover and capability text uses deterministic templates with profile data.
The system cannot author prices, signatures or legal declarations on behalf of a company.

**Evaluation.** A separate structured model call checks every response against its
requirement for clarity, relevance, support, adequacy and attachment gaps. Unknown IDs,
omitted rows and duplicate findings fail closed. Independent checks cover required
profile values, source freshness, mandatory flags, attachments and closing time.
Unsupported claims are withheld. Each row records requirement ID and text, classification,
status, supporting evidence, citation, deficiency and corrective action. Supported means
the draft has passed those checks at generation time. Only an authorised reviewer can
approve a simulation.

**Revision and persistence.** The preparation operation counts once against the parent
tool budget. A nested StateGraph uses a fresh in-memory saver for iteration counters.
Its working text and binaries are private to the operation. Correctable findings trigger
another source selection for affected responses and a full re-evaluation. Limits.revisions
defaults to two additional passes and allows zero to five. No evidence means no automatic
revision. The parent routes unresolved mandatory or unknown classifications straight
to the input interrupt. Optional gaps appear in the report without blocking readiness.
A human retry reloads the sources and starts a new bounded cycle under the same application.

Each pass renders four editable DOCX files and a JSON report. The renderer checks ZIP
integrity and reopens the Word files. Migration 004 stores reports in application_versions
and the original ZIP bytes in application_archives. Version numbers increase per
application. The entire bounded cycle commits in one transaction. A failure before
commit rolls back that cycle. A replay after commit recognises the completed preparation
step and reuses its version. PostgreSQL checkpoints retain references and flags only.
Historical archives contain copies of evidence. Removing a library file does not purge
those historical copies. Apply a retention policy before using confidential data.

The approval digest is the SHA-256 of the exact stored archive. At simulation the graph
checks the latest version, stored readiness, archive bytes, deadline and a separate
fingerprint of the profile, tender, requirements, assessments and document revisions.
A changed archive or changed source blocks the receipt. A draft created before migration
004 has no validated archive and must be prepared again.

### Workflow state and transitions

```mermaid
stateDiagram-v2
    [*] --> running
    running --> running: revise plan or retry
    running --> waiting: evidence or approval needed
    waiting --> running: authorised response
    waiting --> blocked: approval no longer valid
    waiting --> cancelled: cancel or reject
    running --> blocked: policy denial, budget or loop
    running --> waiting: invalid output or exhausted retries
    running --> completed: permitted finish
    completed --> [*]
    blocked --> [*]
    cancelled --> [*]
```

The TypedDict in `agents/contracts.py` keeps JSON-compatible identifiers, the objective,
plan, active and completed tasks, discovered and selected tenders, assessment summaries,
missing references, draft and approval IDs, tool outcomes, errors, retries, counts,
response and submission IDs, lifecycle status and next steps. It excludes source files,
raw extracted passages, credentials and model conversations. Treat objectives as
persisted data. Never paste sensitive material into them.

[Send and conditional edges](https://docs.langchain.com/oss/python/langgraph/graph-api)
fan out independent assessment jobs. Each worker inherits checkpointing from its parent,
uses a separate repository transaction and emits only its own results. Reducers merge
assessments by tender UUID, retry and result maps by task key, errors by concatenation
and calls by addition. The join rebuilds the shortlist in discovery order.

Default bounds are 16 supervisor decisions, 24 logical operation attempts, four parallel
evaluations and two retries. The tool budget covers each dispatched operation and retry,
including each parallel worker. It excludes supervisor inference, internal SQL statements,
checkpointing and audit writes. Retry capacity is reserved across the batch before dispatch.
[RetryPolicy](https://docs.langchain.com/oss/python/langgraph/fault-tolerance) handles
transient connection, timeout and rate limit errors. Refused actions and invalid outputs
do not retry. A third repeated action with the same batch, missing items and shortlist
stops the loop. The graph recursion limit is an additional guard.

### Checkpoints, approval and recovery

The migration CLI runs PostgresSaver.setup on an autocommit connection after SQL migrations.
Use a fresh workflow UUID per application and one explicit target per preparation run.
A search never starts applications implicitly. The host can preallocate workflow_id to
retain a recovery handle even if start is interrupted. The thread key combines company
and workflow UUIDs. A PostgreSQL advisory lock serializes invocations of each thread.
Domain writes and [checkpoints](https://docs.langchain.com/oss/python/langgraph/persistence)
use separate transactions. Synchronous checkpoints, deterministic IDs, conditional
writes and unique receipt keys enable replay. Model calls and read-only tools can repeat
after a crash. There is no guarantee of exactly-once provider billing.

- Call recover without a reply to continue unfinished work, inspect an interrupt or read
  a terminal result. It never grants approval. Resolve a draft through application_thread
  or resume_application. Use a new workflow for a changed objective.
- A trusted host authenticates the actor and supplies the authorisation callback. A
  [LangGraph interrupt](https://docs.langchain.com/oss/python/langgraph/interrupts)
  pauses the graph. Streamlit holds no authoritative workflow state.
- The supervisor reads existing simulated responses once. The independent inbox worker handles subsequent events in child workflows.

#### Interruption

```mermaid
sequenceDiagram
    participant G as Supervisor or worker join
    participant E as Escalation node
    participant DB as PostgreSQL
    participant H as Human node
    participant U as Host
    G->>E: Wait for evidence, review, approval or failure recovery
    E->>DB: Save deterministic request and interruption event
    DB-->>E: Commit or return existing request
    E->>H: Checkpoint prompt and request ID
    H->>DB: Persist interrupt and pending task
    H-->>U: Interrupt ID, actions and evidence references
```

The escalation node commits before the interrupt node starts. Replaying the interrupt
therefore creates no request. Migration 005 stores the context and eventual reply in
human_requests. Migration 006 backfills profile and assessment defaults for optimistic updates. Each context contains workflow ID, tender ID, reason codes, required
action, evidence UUIDs, available decisions, package number, version UUID, application
row revision and archive digest. Before drafting, the package number is zero and the
version UUID is null. A source failure before selecting a tender has a null tender ID.
Submission also creates a separate immutable ApprovalRequest with the same context.

A missing mandatory document, absent pricing schedule, unreadable source, uncertain fit,
unknown mandatory status or unverified evidence prevents approval. Explicitly flagged
BusinessProfile.unverified_fields stop drafting. Opposing active eligible and ineligible
assessments for a required item are a conflict. Resolve it in the business records and
mark obsolete assessments superseded. Document presence and human replies alone cannot
verify a claim. Broad searches and category inventories remain advisory.

Applications and Agent Activity share the evidence review form. It separates the
saved version's validation findings from current profile and document data. For an
input interrupt, the portal authenticates the reviewer, locks the workflow, checks
the active interrupt and version, and saves scoped corrections in one database
transaction. New eligibility assessments require an explicit reviewer confirmation,
a current verified document, a location and a rationale. Conflicting or negative
assessments cannot be overridden here. Files use the existing ingestion pipeline.
After commit, only record IDs pass to the standard resume path. If resumption fails,
saved corrections remain available through **Corrected records**.

#### Resumption

```mermaid
sequenceDiagram
    participant U as Authenticated host
    participant W as Workflows
    participant DB as PostgreSQL
    participant G as LangGraph
    U->>W: recover(workflow_id, actor, reply)
    W->>DB: Lock business thread and load latest checkpoint
    W->>W: Check authority, interrupt, decision and request binding
    W->>G: Command with resume keyed by interrupt ID
    G->>DB: Reload request and current evidence
    alt Revision or corrected information
        G->>DB: Record actor and reference IDs, clear prior authorisation
        G->>G: Reassess, prepare next version and pause for review
    else Application review accepted
        G->>G: Finish preparation or request separate submission approval
    else Submission authorised
        G->>DB: Persist version-specific approved snapshot
        G->>G: Supervisor may select simulation
    else Rejected or cancelled
        G->>DB: Record cancellation and withdraw pending draft
    end
    G-->>U: Next interrupt or terminal state
```

Decisions use the current interrupt ID. Review and submission also require the matching
request ID and digest. A repeated reply for a consumed interrupt is refused. A replay of
the same node after a commit can reuse the same actor and decision. A revision retains
completed history, invalidates the previous gate and reloads the data. Information is
provided as references to scoped records that the host has already corrected.
Approval is checked against the current application row, immutable version, exact bytes,
source fingerprint, eligibility and deadline. Simulation rechecks authority and these
conditions immediately before writing. Historical approved snapshots remain auditable
when a change makes them unusable. Older pending checkpoints without this gate context
must be restarted as new workflows before simulation.

#### Error recovery

```mermaid
sequenceDiagram
    participant G as Graph
    participant T as Tool
    participant DB as PostgreSQL
    participant H as Human
    alt Read or replay-safe operation
        G->>T: Invoke within reserved budget
        T-->>G: Transient error
        loop Bounded exponential backoff
            G->>T: Retry eligible operation
        end
        opt Attempts exhausted and fallback unavailable
            G->>H: Interrupt with failure reference
        end
    else Simulated submission
        G->>DB: Reserve or find operation for this version
        G->>DB: Look up matching receipt on replay
        opt No receipt and current approval valid
            G->>DB: Commit receipt and simulated status atomically
        end
        Note over G,DB: Timeout or crash may hide the commit
        G->>DB: Reconcile by deterministic receipt ID
        alt Receipt matches
            G->>DB: Confirm operation and reuse receipt
        else Uncertain and no receipt
            G->>H: Pause before explicit retry
            H->>G: Retry
            G->>DB: Reconcile again before any write
        end
    end
```

| Error kind | Recovery |
| --- | --- |
| transient | Connection failures, timeouts and rate limits use bounded backoff on replay-safe tasks. Initial delay is 50 ms with factor 2 and jitter. |
| permanent | Stop automatic attempts. Investigate through the failure interrupt. |
| validation | Malformed structured output pauses for correction. |
| permission | Denied routes and stale authority block execution. Unauthorised host replies leave the interrupt intact. |
| human_action_required | Missing evidence or write conflict needs human intervention. |

An optional source callback returns a bounded search result or a legacy UUID filter.
When unavailable, the graph uses that catalogue and records the fallback. Without a
local result it retries within budget. PDF text extraction can fall back to configured
OCR on blank pages or parser errors. Unreadable evidence stays in manual review.

Submission has no automatic retry policy. The operation key derives from workflow,
version UUID and digest. A unique company/version constraint protects reservations.
A separate receipt key and unique application/version constraint protect the effect.
The receipt and application update share a transaction. An acknowledgement failure
triggers a fresh read. A crash leaves a started operation for replay. PostgreSQL is the
sole authority for simulated receipts, so a missing receipt after reconciliation means
there was no committed effect. An inconsistent confirmed operation blocks execution.
If the database itself is unavailable, restore connectivity and recover the same thread.

## Simulated receipts and response follow-up

The supervisor calls the injected TenderSubmissionService. The only implementation,
SimulatedTenderSubmissionService, reserves an operation and runs the local simulation
under the existing approval policy. It checks the approved version against the current
manifest and mandatory validation rows, then rechecks the closing time and evidence.
The immutable SubmissionRecord stores its UUID, SIM reference, status, application,
approval, version and digest. Its creation timestamp is the submission time. The
operation record separately tracks uncertain or confirmed execution.

Migration 007 adds an inbox and notifications. Every simulated delivery has a stable
event UUID. Repeating the same event and receipt returns the original ID. A different
message or receipt under that key is rejected. Composite foreign keys scope each link
to the configured business. Legacy responses may lack child links.

```mermaid
sequenceDiagram
    participant UI as Demo or test
    participant DB as PostgreSQL
    participant W as APScheduler worker
    participant G as Follow-up StateGraph
    participant H as Authorised reviewer
    UI->>DB: Insert event UUID for simulated receipt
    W->>DB: Poll unprocessed IDs
    W->>G: Lock and start or recover event thread
    G->>DB: Resolve receipt, application and supervisor thread
    G->>G: Match template or validate structured interpretation
    G->>DB: Commit response, notification, execution and event
    alt Exact acknowledgement
        G->>DB: Checkpoint completed
    else Consequential or custom notice
        G->>DB: Checkpoint review interrupt
    end
    G-->>W: Durable state
    W->>DB: Mark inbox delivery processed
    UI->>DB: Read scoped notifications and source evidence
    opt Human records local review
        H->>G: Command with matching interrupt and verified actor
        G->>DB: Persist reviewer, timestamp and completion
    end
```

### Delivery and recovery

The [APScheduler blocking scheduler](https://apscheduler.readthedocs.io/en/3.x/modules/schedulers/blocking.html)
runs one interval job in a separate process. It coalesces missed runs and prevents
overlapping polls in one worker. PostgreSQL holds the backlog. The schedule can be
recreated on startup. A failed event remains pending while later events can progress.
The ResponseProvider contract supplies pending identifiers and acknowledges durable
delivery. SimulatedInbox stores the messages and validates receipt ownership.

The child thread UUID derives from the business and event UUIDs. Its AgentExecution
references the same application as the supervisor. The response records both thread
IDs. An advisory lock serialises delivery and review of that event. Distinct notices
can await review independently, even after the originating thread has completed.
The follow-up graph checkpoints only identifiers and status. The original workflow
keeps its historical snapshot. Notifications show subsequent events.

A crash before the domain transaction commits can repeat classification. After commit,
deterministic row keys let replay reuse the stored result. After checkpointing but
before inbox acknowledgement, redelivery returns the existing interrupt or terminal
state. Database uniqueness protects both the event-to-response and response-to-notification
relationships. Processing an inbox item does not clear its human review.

### Classification and authority

Only the six exact synthetic templates bypass semantic classification. The optional
ChatResponseClassifier uses structured LangChain output with raw tracing disabled. Its
summary, dates, deadlines and requested actions must be literal excerpts. This checks
provenance. A reviewer still needs to verify meaning. Suspected injection, invalid output, unavailable
models and ambiguous interpretations route to manual review. Recommendations come
from a category allowlist. The UI renders the original and extracts as untrusted plain
text. Only a known acknowledgement closes automatically. All other notices interrupt.
The follow-up graph has no submission, communication, pricing or contract tools.
An authorised review only records that a human checked the message.

### Observability and evaluation

AgentExecution links the thread and application. AgentEvent records the workflow,
action, short summary, tool name where applicable, result status, step, attempt,
opportunity where applicable and elapsed milliseconds. Events avoid raw exception
messages and document contents. Error classifications and retry counts are checkpointed.
The offline suite uses synthetic records, a synchronization barrier for parallelism and
alternative supervisor choices. Integration tests recreate the graph against PostgreSQL
after a human pause and a simulated process stop.

#### Trace boundary

```mermaid
flowchart LR
    G[Graph invocation or continuation] --> S[Supervisor and worker spans]
    S --> T[Tool and retrieval spans]
    S --> M[Structured chat usage callback]
    S --> H[Interrupt, retry and reconciliation markers]
    T --> B[Per-invocation counters and timings]
    M --> B
    H --> B
    B --> P[(Scoped invocation_metrics)]
    B -->|Explicit enablement and key| L[LangSmith allowlisted runs]
    P --> R[Local metrics report]
    A[(Agent executions and events)] --> R
```

The supervisor workflow and response graph open a fresh trace on each invocation.
Inspecting a paused thread creates no new invocation. A context variable links children
to their parent through LangGraph fan-out. Independent workers append their own spans.
The common tool wrapper disables ambient tracing before parsing tool input. Retrieval
and structured chat calls use the same boundary. Export occurs after execution.

Only fixed operation names, run kinds, newly generated trace IDs, parent links,
timestamps, a generic failure marker and numeric input/output counts cross the SDK
boundary. Unknown operation names collapse to a generic tool label. The SDK receives
empty inputs and outputs, with runtime environment collection disabled. Provider
credentials authenticate the client only. Keep the project name non-sensitive.
The remote trace ID changes on resumption. Correlation across restarts stays local.
The implementation uses the [LangSmith masking controls](https://docs.langchain.com/langsmith/mask-inputs-outputs)
and [LangChain usage callback](https://reference.langchain.com/python/langchain-core/callbacks/usage/UsageMetadataCallbackHandler).

#### Metric definitions

Migration 011 adds an append-only repository record linked to its business and
execution by composite foreign key. A separate transaction writes a snapshot after
each invocation. Telemetry errors produce fixed warnings and do not retry business
actions. A hard process exit or failed counter write can lose observations. Counts
cover recorded attempts, including genuine re-execution after a crash. Consult the
submission ledger for authoritative receipts. Remote export is best effort.

| Measure | Population and calculation |
| --- | --- |
| Completion | Completed executions divided by all scoped executions, including active runs and response follow-ups |
| Average completed seconds | Mean elapsed time from execution creation to final update including human wait |
| Logical tool success | Successful terminal tool events divided by all recorded tool events. Internal retries count separately |
| Human escalation | Distinct interrupted executions divided by all executions, including subsequently resumed runs |
| Error recovery | Supervisor or worker invocations that continued after errors divided by all invocations with handled errors. Multiple attempts in a single step count as one incident |
| Retries | Actual graph supervisor and worker attempts after the first |
| Duplicate prevention | Existing validated simulated receipts reused on another submission attempt |
| Token usage | Sum of provider-reported chat input and output tokens. Missing usage is counted separately |
| Cost | Per-call token totals multiplied by configured exact model prices per million. Missing usage, absent pricing or cache reads leave aggregate cost unknown |

No model price is inferred. Embeddings, infrastructure costs, external provider retries
and standalone tools outside a graph are outside the local cost report. The report
uses a repeatable-read database snapshot. Event-based rates include older records.
Invocation-based counters have no historical backfill. The [evaluation report](EVALUATION.md)
describes offline labels, measured results and separate live checks.

## Setup references

- [pgvector installation and Docker tags](https://github.com/pgvector/pgvector#docker)
- [Compose health checks](https://docs.docker.com/compose/how-tos/startup-order/)
- [Pydantic Settings](https://docs.pydantic.dev/latest/concepts/pydantic_settings/)
- [Streamlit AppTest](https://docs.streamlit.io/develop/api-reference/app-testing/st.testing.v1.apptest)
