# TenderPilot AI

A Python 3.12 portfolio project for South African tender management. The current milestone
includes a business profile editor, cited vector search and editable Word application packages.
A separate LangGraph API supports local opportunity evaluation, draft preparation,
human approval and simulation. The project will never submit a real tender.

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

## Business profile

Use this local editor with synthetic data only. Anyone with access to the running app
can edit its configured company. There is no user authentication yet.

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
Save a business profile and open **Documents** in the Streamlit sidebar. Use **Process upload**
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
With the local database running, open **Applications** and select an existing tender.
Set the following options in your private .env and restart Streamlit.

| Setting | Purpose |
| --- | --- |
| OPENAI_API_KEY | Private key for live provider calls |
| TENDERPILOT_CHAT_MODEL | A model available to your account with structured tool calling |
| ENABLE_EMBEDDINGS | Set to true for pgvector retrieval. Index the relevant documents first. |
| MAX_DRAFT_REVISIONS | Additional attempts after the initial draft, from 0 to 5. Default 2. |

**Prepare new draft** starts a new workflow. Processing can send the objective, business
capabilities, requirements and selected evidence excerpts to OpenAI. Use synthetic data.
With embeddings disabled, the draft can still cite existing assessment references and
explicitly requested profile fields. Semantic retrieval requires embeddings.

The current catalogue, requirements, verified documents and eligibility assessments must
already exist. Uploading a file never verifies it. The application does not automatically
import tender notices or certify business documents. See the
[synthetic end-to-end example](tests/integration/test_application_package.py) for record setup.

Choose a saved version under **Validation history** to review each requirement and download
the ZIP. Reading an existing draft requires database access only. Each archive contains
an editable cover letter, capability statement, response document, preparation checklist,
validation.json and any required, verified attachments available for that version.

A draft can be downloaded while incomplete. Bracketed placeholders specify what is missing
and where to check. Mandatory gaps suspend the workflow before approval. Optional gaps
remain visible for review. The page cannot sign, approve or submit. Use the Python
resume API through an authenticated host after correcting the source records. Revisions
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
The chat model can run independently of ENABLE_EMBEDDINGS. Save a profile first. Discovery uses existing
catalogue rows. No procurement websites are contacted.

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
