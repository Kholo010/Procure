# TenderPilot AI architecture

## Current boundary

The Streamlit editor uses an application service and a company-scoped repository. The database adapter validates local settings
and opens a Psycopg connection on demand. Compose provisions PostgreSQL 17, pgvector and
a non-superuser role with its own schema. The migration command initializes domain and LangGraph checkpoint tables.
The Streamlit Applications page calls a Python service boundary. OpenAI reasoning and embedding
calls require explicit configuration. No scheduler or external procurement connector runs.

| Location | Responsibility |
| --- | --- |
| app/ | Render application views and collect decisions |
| src/tenderpilot/domain/ | Deterministic eligibility rules, evidence and approval invariants |
| src/tenderpilot/application/ | Use cases, typed service interfaces and event handling |
| src/tenderpilot/agents/ | Document tools, routing policy, reasoning contracts and graph execution |
| src/tenderpilot/infrastructure/ | Persistence, retrieval, provider and scheduling adapters |
| infra/postgres/ | First-volume database initialization |
| tests/unit/ and tests/integration/ | Offline checks and opt-in database tests |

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
| SubmissionRecord | Approved request for the same application, version and digest |
| TenderResponse | One simulated receipt |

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
The graph can simulate a receipt. There is no approval UI or built-in identity provider.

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
to the configured provider. Use fictional data. Tracing is disabled during graph calls.

### Implemented graph

```mermaid
flowchart TD
    Start([START]) --> S[Supervisor and route policy]
    S -->|discover| D[Open catalogue tool]
    S -->|documents| C[Document inventory tool]
    S -->|evaluate via Send| E
    subgraph E[Parallel evaluation subgraphs]
        W[Assess evidence and capability fit] --> L[Apply shortlist policy]
    end
    S -->|prepare| P[Draft and review subgraph]
    S -->|input or approval| H[Human interrupt]
    H -->|Command retry or approved| S
    H -->|Command cancel or reject| T[Persist terminal status]
    S -->|submit| A[Check approval and record simulation]
    S -->|monitor| M[Read simulated responses]
    D --> J[Reduce results and check failures]
    C --> J
    E --> J
    P --> J
    J -->|unresolved draft| H
    A --> J
    M --> J
    J -->|success| S
    J -->|failure| T
    S -->|finish, stop or invalid route| T
    T --> End([END])
```

Every supervisor turn produces a goal, remaining plan, next action, optional candidate
IDs, category selection and a short decision label. The first valid goal is fixed.
`policy.py` checks the plan vocabulary for that goal and validates the immediate action
against the actual state. Only that action runs. The supervisor revisits the plan after
each result. A model cannot set scope, grant simulation permission, choose a reviewer
or import arbitrary tools. Invalid output stops execution.

| Objective | Available paths and constraints |
| --- | --- |
| Find suitable transport tenders | Search the local open catalogue. Evaluate a subset or the next batch. After a match, finish early or inspect remaining IDs. |
| Evaluate a specific tender | Supply a scoped tender UUID. Skip discovery and return fit, eligibility and assessment references. |
| Identify missing compliance documents | Compare requested categories to current uploads. An empty category selection checks the general inventory. Missing categories are advisory. |
| Prepare an application | Check inventory first or evaluate first. Save each draft. Interrupt on mandatory gaps before approval. |
| Simulate an application | Requires a target, explicit host opt-in and approved digest. Monitor the simulated receipt once. |
| Resume an existing application | Resolve its stored thread with resume_application and continue the original objective. |

Discovery searches existing TenderOpportunity rows only. The workflow uses typed
LangChain tools for open listings and category inventory. Inventory excludes expired,
rejected, superseded and review-only records. A shortlist can include a potential fit
pending evidence review. Confirmed mandatory ineligibility and closed tenders cannot
advance. The workflow reads persisted requirement assessments and never promotes a
model judgment or document upload to verified status.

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
    M -->|Yes| S[Return to supervisor for review or approval]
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
    waiting --> running: authorized retry or approval
    waiting --> cancelled: cancel or reject
    running --> blocked: policy denial, budget or loop
    running --> failed: invalid output or exhausted retries
    running --> completed: permitted finish
    completed --> [*]
    blocked --> [*]
    failed --> [*]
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
- An [interrupt](https://docs.langchain.com/oss/python/langgraph/interrupts) returns its
  ID and evidence gaps or the current draft, request ID and digest. A trusted host must
  authenticate the actor and implement the authorization callback. Use retry after
  correcting records outside the graph, or cancel. A retry re-evaluates evidence.
- Approval accepts only approve or reject with the exact interrupt ID, request ID and
  digest. Command resumes the same thread. The decision is an immutable snapshot.
  Simulation rechecks actor authority, open status, verified evidence, package version
  and the archive and source digests described above. Changes block the effect. Rejection withdraws
  the draft. There is no network submission adapter.
- Monitoring reads existing simulated responses and recommends a next action. With no
  response it recommends checking later. Polling and response generation are outside
  this graph.

### Observability and evaluation

AgentExecution links the thread and application. AgentEvent records the workflow,
action, short summary, tool name where applicable, result status, step, attempt,
opportunity where applicable and elapsed milliseconds. Events avoid raw exception
messages and document contents. Error classifications and retry counts are checkpointed.
The offline suite uses synthetic records, a synchronization barrier for parallelism and
alternative supervisor choices. Integration tests recreate the graph against PostgreSQL
after a human pause and a simulated process stop.

## Setup references

- [pgvector installation and Docker tags](https://github.com/pgvector/pgvector#docker)
- [Compose health checks](https://docs.docker.com/compose/how-tos/startup-order/)
- [Pydantic Settings](https://docs.pydantic.dev/latest/concepts/pydantic_settings/)
- [Streamlit AppTest](https://docs.streamlit.io/develop/api-reference/app-testing/st.testing.v1.apptest)
