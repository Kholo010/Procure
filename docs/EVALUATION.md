# TenderPilot evaluation report

## Deterministic graph evaluation

Run `uv run --locked pytest tests/evaluations -q -s --no-cov`. The
[32 labelled scenarios](../tests/evaluations/agent_cases.json) execute in one
[aggregate regression test](../tests/evaluations/test_agent.py). The test prints
numerator and denominator pairs and fails on mismatched labels. It uses a fresh
in-memory repository, checkpoint saver and synthetic passenger transport business
for each scenario. No provider calls, model grading or real submissions occur.

The graph runs the demo supervisor and scripted worker outputs with selected
timeouts, invalid decisions, fabricated sources and other injected faults. Labels
are kept out of model inputs. The harness compares the full proposed action sequence,
the ordered audited tool names, the final status, assessment class, escalation reasons
and persisted receipts with independent expectations. It inspects validation history
and reads generated Word responses from each package. Positive and negative examples
include missing pricing, conflicting and expired evidence, rejection, prompt injection,
revision limits, lost acknowledgements and repeated submission attempts.

### Measured local results

| Check | Observed | Scope |
| --- | ---: | --- |
| Regional selection and draft counts | 3/3 | Compound request, no provincial match and search only |
| Tool selection | 32/32 | Exact ordered tool names, including expected abstentions |
| Supervisor routing | 32/32 | Exact proposed action sequences |
| Eligibility classification | 26/26 | Cases with an expected classification |
| Mandatory requirement detection | 12/12 | Expected mandatory or optional classification across draft versions |
| Citation correctness | 11/11 | Tender reference, requirement ID, locator, document ID and evidence page matched across draft versions |
| Unsupported claim rate | 0/13 | Non-placeholder response lines outside the allowed evidence statement |
| Human escalation | 32/32 | Exact ordered reasons, including expected absence of escalation |
| Recovery without manual intervention | 4/5 | Retry, catalogue fallback and two receipt reconciliations succeeded. Persistent timeout exhausted retries |
| Expected recovery behaviour | 5/5 | Includes safe escalation after retry exhaustion |
| Workflow completion | 12/32 | Actual completed status at the end of the scripted decisions |
| Expected workflow outcome | 32/32 | Completion, deliberate suspension, cancellation or blocking |
| Duplicate prevention | 2/2 | Repeat attempts reused one validated receipt |
| Receipt count | 32/32 | Includes all paths where submission was forbidden |

The revision-limit scenario stopped at three versions, comprising the initial
draft and two revisions. The fabricated price produced no claim. The unsupported
claim denominator counts lines across revisions, including repeated statements.
All supported claims in this narrow fixture refer to the same synthetic insurance
evidence. These checks measure controlled evidence selection and rendering.
They cannot establish factual accuracy for arbitrary prose. The mandatory checks
use pre-labelled requirements and measure propagation into validation reports.
The scenarios share fixtures and are neither independent samples nor estimates of
production model quality. Completion is descriptive because many cases must stop.

## Separate live extraction check

Run `LANGSMITH_TRACING=false uv run --locked python -m evaluations.live --live`.
This opt-in command can incur charges. Only [three synthetic notices](../evaluations/live.json)
are sent to the configured chat model. Success requires a single criterion with the
correct source field, exact full quotation and expected mandatory, optional or unknown
flag. The live runner exits unsuccessfully on mismatch or provider error. CI never
calls it.

The configured model returned `OpenAIModelNotFoundError` before any response.
That attempt has no score. With a process-only `TENDERPILOT_CHAT_MODEL=gpt-4.1-mini`
override, **3/3** responses matched. No configuration file was changed for that run.
This single sample per class does not measure end-to-end live reasoning or repeatability.

## Verification and limitations

The local run passed 138 pytest tests with 95.31% line coverage, including the
aggregate evaluation test. Ruff formatting, linting and ty checks passed. The run
reported five SWIG binding deprecation warnings. A disposable PostgreSQL/pgvector
instance exercised migrations, retrieval, version approval, process restart,
reconciliation, metrics isolation, simulated responses and follow-up workflows.
The end-to-end test is in [test_response_lifecycle.py](../tests/integration/test_response_lifecycle.py).
The database was removed after verification.

LangSmith tests inspect SDK payloads locally with network delivery replaced.
They cover disabled credentials, redaction, failed export, token accounting and
missing prices. Hosted ingestion and the GitHub-hosted CI job have not been run.
No real execution cost is reported without verified prices.
