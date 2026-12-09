# AI triage PoC

A proof of concept exploring how conventional software, GIS checks and AI can
support Natural England caseworkers in triaging planning consultations from
local planning authorities (LPAs).

Given a consultation email, the pipeline gathers the evidence a caseworker
would look for and classifies the consultation as `necessary` or `unnecessary`
against the consultation checklist, showing the answer and evidence for each
checklist item. Caseworkers can review the results in a Streamlit app.

> **Status:** discovery PoC, not a production system. It supports caseworkers;
> it does not make final decisions, draft responses or send anything. All
> outputs are experimental and need human review.

## Contents

- [How it works](#how-it-works)
- [Repository layout](#repository-layout)
- [Getting started](#getting-started)
- [Running a consultation](#running-a-consultation)
- [Routes and versions](#routes-and-versions)
- [Evaluating accuracy](#evaluating-accuracy)
- [Reviewer app](#reviewer-app)
- [Deployment](#deployment)
- [Tests](#tests)
- [Further documentation](#further-documentation)
- [Component reference](#component-reference)

## How it works

```mermaid
flowchart LR
    email[Consultation email<br>.eml / .msg] --> intake[1. Case intake]
    intake --> documents[2. Document screening]
    documents --> spatial[3. Spatial screening]
    spatial --> decision[4. Decision]
    decision --> run[(run.json<br>in S3)]
    run -. loaded outside this repo .-> database[(PostgreSQL)]
    database --> app[Reviewer app]
```

| Stage | What it does | External systems | LLM calls |
|---|---|---|---|
| 1. Case intake | Parses the email and attachments and extracts the LPA reference, LPA website, consultation date, proposal summary and consultation-type signals (EIA, amendment, conditions, pre-application, prior approval, minerals/waste). | S3, Bedrock | One extraction call, plus one to tidy the LPA website |
| 2. Document screening | Finds the application on the LPA's Idox Public Access portal, reads its metadata, site boundary and document list, selects relevant documents (regex rules, then LLM ranking) and extracts development and environmental evidence from them. | LPA portal, S3, Bedrock | Ranking, batched pre-screening, one consolidation call |
| 3. Spatial screening | Runs local GIS checks (urban/rural, best and most versatile (BMV) agricultural land, protected landscapes), looks up the site's Impact Risk Zone (IRZ) codes and asks an LLM which IRZ categories apply to this development. | Internal IRZ service, local GIS data, S3, Bedrock | One call |
| 4. Decision | Applies the checklist rules below deterministically and returns a classification, a confidence and the evidence per item. | S3 | None (route `s3_v4` adds an advisory explanation) |

An orchestrator runs the stages in this fixed order. Between stages it checks
the required fields listed in
[orchestrator.yaml](environment/configs/orchestrator.yaml), stops at the first
failing stage and saves a run record (`run.json`) with `run_id`,
`consultation_id`, each stage's output under `stage_outputs`, and `errors`.

There are two entry points:

- **S3 orchestrators** start from an email file and store every stage's
  artifacts in S3. Each version is a fixed combination of stage versions and
  prompts, called a route (see [Routes and versions](#routes-and-versions)).
  These are used for end-to-end evaluation.
- **Local orchestrator** starts from already-extracted case intake JSON, runs
  the other three stages and saves runs on local disk.

### Decision checklist

Each item is `yes` when its rule holds:

| Item | Rule | Source |
|---|---|---|
| 1b | EIA screening or EIA scoping signal is `yes` | Case intake |
| 1c | Amendment signal is `yes` | Document screening |
| 1d | Conditions signal is `yes` | Case intake |
| 1e | Pre-application signal is `yes` | Case intake |
| 1f | Prior approval signal is `yes` | Case intake |
| 1g | Existing minerals/waste signal is `yes` in either stage | Case intake, document screening |
| 1h | New minerals/waste signal is `yes` in either stage | Case intake, document screening |
| 1i | Site overlaps BMV land by more than 20 ha | Spatial screening |
| 1j | IRZ "All Consultations" answer is 1 | Spatial screening |
| 1k | Any IRZ category answer is above 0 | Spatial screening |

The classification is `necessary` when any deciding item is `yes`, otherwise
`unnecessary`. From route `s3_v2`, items 1c-1e are returned as `flags` for the
caseworker and no longer decide the classification. From `s3_v3`, 1k is also
`yes` when any IRZ strategic solution applies. Confidence is the highest known
confidence among `yes` items for a `necessary` outcome, otherwise the lowest
known confidence.

## Repository layout

```text
backend/
  orchestrator/
    implementations/      orchestrator.py (local) and s3_orchestrator_v1-v4.py (routes)
    tools/                Required-field checks and stage hand-off helpers
  src/
    case_intake/          Email parsing and extraction
    document_screening/   LPA portal client, document selection and screening
    spatial_screening/    GIS checks, IRZ clients and IRZ category answers
    decision/             Checklist rules and the optional decision review
    utilities/            LLM client, document parser, JSON parsing, S3 and HTTP helpers
environment/
  configs/                Pipeline settings
  model_configs/          Model connection YAMLs (only the placeholders are tracked)
  .env.example            Example local secrets file
data/                     GIS layers, IRZ code table, LPA lookups and mock outputs
frontend/app/             Streamlit reviewer app
infra/                    Terraform for the reviewer app's AWS deployment
pre_processing/           Offline script that builds clean consultation emails
tests/                    Unit tests and evaluation scripts
testing/                  Testing notes
notebooks/                Local exploration and scoring notebooks (git-ignored)
Dockerfile                Reviewer app image
build_push_image_ecr.py   Builds and pushes the reviewer app image to ECR
```

Each stage folder under `backend/src/` has `implementations/` (runnable
versions of the stage), `tools/` (helpers named by purpose) and, where an LLM is
used, `prompts/` (versioned Markdown prompts).

`data/emails/`, `data/runs/`, `data/temp/` and the OS Open Built Up Areas
GeoPackage are git-ignored.

## Getting started

### Prerequisites

- Python 3.12 (local development is pinned to 3.12.12 in `.python-version`)
  and [uv](https://docs.astral.sh/uv/).
- AWS credentials (for example an SSO profile) with Amazon Bedrock access to
  the configured models and read/write access to an S3 bucket for run
  artifacts. The default region is `eu-west-2`.
- Permission to use the internal IRZ endpoint (`irz.geodata.org.uk`), which is
  granted outside this project. Spatial screening cannot run without it.
- The OS Open Built Up Areas GeoPackage at
  `data/OS_Open_Built_Up_Areas_GeoPackage/os_open_built_up_areas.gpkg`,
  downloaded from Ordnance Survey. The BMV land and protected landscape
  geodatabases are already under `data/`.
- Optional: LibreOffice (`soffice`) to convert DOC, DOCX and RTF email
  attachments to PDF, and `antiword` for DOC text. Without LibreOffice, intake
  falls back to text extraction with a warning.
- Optional: [Ollama](https://ollama.com/) to run models locally.

### Install

From the repository root:

```sh
uv sync
uvx pre-commit install
```

Behind TLS inspection, if `uv` fails with `UnknownIssuer`, add `--system-certs`
(for example `uv --system-certs sync`).

### Secret and PII pre-commit hook

A [gitleaks](https://github.com/gitleaks/gitleaks) pre-commit hook blocks
commits containing secrets or PII (email addresses, National Insurance numbers,
UK phone numbers, credentials). Rules live in `.gitleaks.toml` and follow the
Defra shared baseline in `DEFRA/ffc-shared-actions`. `uvx pre-commit install`
installs it once per clone.

If a global `core.hooksPath` is set, `pre-commit install` refuses; either unset
it or install with `GIT_CONFIG_GLOBAL=/dev/null uvx pre-commit install` when the
global hooks chain to `.git/hooks`. Behind TLS inspection, add `--system-certs`
to `uvx` and set `SSL_CERT_FILE` to a bundle containing the corporate CA.

Use example data (`@example.com`, `.test` domains, Ofcom drama numbers) in
fixtures. Allowlist a confirmed false positive in `.gitleaks.toml` with a
comment explaining why it is safe. Never bypass the hook with `--no-verify`.

### Configure models

Model YAMLs in `environment/model_configs/` are git-ignored except the two
placeholders, so create your own. The current
[orchestrator.yaml](environment/configs/orchestrator.yaml) expects:

| File | Used for |
|---|---|
| `bedrock-aws-nova-pro.yaml` | Case intake, decision review (`s3_v4`) |
| `bedrock-aws-gemma-3-27b.yaml` | Document prioritization and pre-screening |
| `bedrock-claude-sonnet-5.yaml` | Document consolidation, spatial screening |

Copy [bedrock-placeholder.yaml](environment/model_configs/bedrock-placeholder.yaml)
to each name and fill in a model or inference profile ID available in your
account, or point `orchestrator.yaml` at your own files:

```yaml
provider: bedrock
api_style: converse
model: <model-or-inference-profile-id>
region: eu-west-2
max_output_tokens: 1500
max_attempts: 1
# aws_profile: <aws-profile>
```

| Field | Meaning |
|---|---|
| `provider` / `api_style` | `bedrock` / `converse` or `ollama` / `openai`. |
| `model` | Bedrock model or inference profile ID, or Ollama model name. |
| `region` | AWS region; required for Bedrock. |
| `aws_profile` | Optional AWS profile; otherwise the default credential chain. |
| `base_url` | Required for Ollama (including `/v1`); optional Bedrock runtime endpoint override. |
| `api_key_env` | Environment variable holding the Ollama key; defaults to `OLLAMA_API_KEY`. |
| `max_output_tokens` | Output token limit (default 1500); thinking may consume it. |
| `connect_timeout_seconds` / `read_timeout_seconds` | Request timeouts (defaults 10 and 120). |
| `max_attempts` | Total tries per call including the first (default 1, no retries). |
| `thinking_level` | Optional `low`, `medium` or `high`; see [LLM client](#llm-client). |

No credentials belong in model YAMLs. Bedrock uses the normal AWS credential
chain. For Ollama, put the key in `environment/.env` (see
[.env.example](environment/.env.example)); local `.env` files are git-ignored.

### Pipeline settings

| File | Controls |
|---|---|
| [orchestrator.yaml](environment/configs/orchestrator.yaml) | Model YAML per stage (`model_configs`) and fields checked between stages (`required_fields`). Paths are relative to the repository root. |
| [document_screening.yaml](environment/configs/document_screening.yaml) | Download concurrency, documents always or never selected (regex rules), pre-screening batching, page images, default inferred site area, and LPA request pacing and retries. |
| [spatial_screening.yaml](environment/configs/spatial_screening.yaml) | Human-review confidence threshold, urban built-up coverage threshold and IRZ request timeout. |

`document_screening` in `model_configs` may be one path or a mapping with
`prioritization`, `pre_screening` and `screening` paths. Omitted or `null`
entries fall back to the `model_config_path` passed to the orchestrator.

## Running a consultation

### End to end from an email (S3 route)

Run from the repository root, in a script or notebook using the project
environment. This makes live calls to S3, Bedrock, the LPA portal and the IRZ
service.

```python
import os

from backend.orchestrator.implementations.s3_orchestrator_v4 import run_s3_consultation
from backend.src.utilities.s3_utils import create_s3_client

# Case intake creates its own S3 client, so set the profile for it too.
os.environ["AWS_PROFILE"] = "my-profile"

run = run_s3_consultation(
    email_file_path="data/emails/necessary/123456/123456 clean.eml",
    consultation_id="123456",
    bucket="my-consultation-bucket",
    prefix="consultations/123456/run-001",
    s3_client=create_s3_client(region="eu-west-2", profile_name="my-profile"),
)
print(run["stage_outputs"]["decision"].get("classification"), run["errors"])
```

All S3 orchestrators have the same `run_s3_consultation` signature, so
switching route is an import change. Optional arguments: `model_config_path`
(fallback for stages missing from `orchestrator.yaml`), `intake_prompt_path`
(overrides the route's intake prompt) and `implementation_config_path` (another
`orchestrator.yaml`). A failure to save `run.json` is added to `errors` rather
than raised.

Use a unique prefix per run: existing objects with the same keys are
overwritten. Outputs are stored as:

```text
<prefix>/case_intake/
<prefix>/document_screening/        # documents, rendered pages, model responses and the result JSON
<prefix>/spatial_screening/spatial_screening.json
<prefix>/decision/decision.json
<prefix>/run.json
```

Consultation documents and extracted evidence may contain personal data, so use
an appropriately controlled bucket.

Raw consultation mailboxes often hold several messages per consultation with
nested attachments. [pre_processing/clean_consultation_emails.py](pre_processing/clean_consultation_emails.py)
builds one clean `.eml` per consultation from the QC emails; see
[pre_processing/README.md](pre_processing/README.md).

### Local orchestrator

The local orchestrator skips email intake: it takes case intake JSON, runs
document screening (a single-call agent), spatial screening and the decision,
and saves `run.json` to a local folder. It uses the model YAMLs in
`orchestrator.yaml`, falling back to the path you pass.

```python
import json
from pathlib import Path

from backend.orchestrator.implementations.orchestrator import run_consultation

case_data = json.loads(Path("case.json").read_text(encoding="utf-8"))
run = run_consultation(
    case_data,
    "environment/model_configs/your-model-config.yaml",
    "data/runs/example",
)
print(run["stage_outputs"]["decision"].get("classification"), run["errors"])
```

An example `case.json`:

```json
{
  "lpa_reference_id": {
    "value": "25/03341/CDPN",
    "status": "stated",
    "confidence": "high",
    "reason": "Reference from the consultation.",
    "evidence": []
  },
  "lpa_website": {
    "value": "https://planning.example.gov.uk/online-applications/",
    "status": "stated",
    "confidence": "high",
    "reason": "Planning authority website.",
    "evidence": []
  },
  "signals": {
    "eia_screening": {"classification": "no_signal", "confidence": "high", "reason": "No signal identified.", "evidence": []},
    "eia_scoping": {"classification": "no_signal", "confidence": "high", "reason": "No signal identified.", "evidence": []},
    "conditions": {"classification": "no_signal", "confidence": "high", "reason": "No signal identified.", "evidence": []},
    "pre_application": {"classification": "no_signal", "confidence": "high", "reason": "No signal identified.", "evidence": []},
    "prior_approval": {"classification": "no_signal", "confidence": "high", "reason": "No signal identified.", "evidence": []},
    "minerals_waste_existing": {"classification": "no_signal", "confidence": "high", "reason": "No signal identified.", "evidence": []},
    "minerals_waste_new": {"classification": "no_signal", "confidence": "high", "reason": "No signal identified.", "evidence": []}
  }
}
```

The case must contain Field objects for `lpa_reference_id` and `lpa_website`
plus the seven case intake signals used by the decision (see `required_fields`
in [orchestrator.yaml](environment/configs/orchestrator.yaml)).

The returned run record has a `run_id`, each stage's output and any errors. A
failed stage stops the flow and returns the completed outputs and error details
so far.

## Routes and versions

Each orchestrator is a route: a fixed combination of stage implementations and
prompt versions. Existing routes are kept unchanged so results stay comparable.

| Route | Orchestrator | Case intake | Document screening | Spatial screening | Decision |
|---|---|---|---|---|---|
| `s3_v1` (as at `1d73f70`) | [s3_orchestrator_v1](backend/orchestrator/implementations/s3_orchestrator_v1.py) | `s3_case_intake_v1` + `case_intake_extraction_v1` | `s3_document_screening_v2` + `prioritize_documents_v1`, `screen_documents_v1`, `consolidate_findings_v1` | `s3_spatial_screening_v1` + `answer_irz_category_v1` | `s3_decision_v1` |
| `s3_v2` (1c-1e as flags, tightened prompts) | [s3_orchestrator_v2](backend/orchestrator/implementations/s3_orchestrator_v2.py) | `s3_case_intake_v1` + `case_intake_extraction_v2` | `s3_document_screening_v2` + `prioritize_documents_v1`, `screen_documents_v2`, `consolidate_findings_v1` | `s3_spatial_screening_v2` + `answer_irz_category_v2` | `s3_decision_v2` |
| `s3_v3` (strategic solutions in 1k) | [s3_orchestrator_v3](backend/orchestrator/implementations/s3_orchestrator_v3.py) | as `s3_v2` | as `s3_v2` | `s3_spatial_screening_v3` + `answer_irz_category_v3` | `s3_decision_v3` |
| `s3_v4` (decision reason and opinion) | [s3_orchestrator_v4](backend/orchestrator/implementations/s3_orchestrator_v4.py) | as `s3_v2` | as `s3_v2` | as `s3_v3` | `s3_decision_v4` + `review_decision_v1` |

The local route ([orchestrator.py](backend/orchestrator/implementations/orchestrator.py)
with `document_agent`, `irz_code_agent` and `decision_module`) is not versioned
and uses the v2 prompts. Implementations with no route:
`s3_document_screening_v1` (earlier S3 document agent without consolidation),
and the local `prioritized_document_agent` and `spatial_agent`
(`answer_irz_question_v1`).

Naming convention:

- Orchestrators are `<storage>_orchestrator_v<N>.py` and stage implementations
  are `<storage>_<stage>_v<N>.py`, with N in chronological order. All versions
  of one storage and stage keep the same entry function. The module docstring
  says what the version changes.
- Prompts are `<name>_v<N>.md`. Never edit a prompt an existing route uses;
  copy it to the next version.
- Tools are named by purpose and are not versioned. Do not change behaviour an
  existing route relies on; add a new function or file.
- To try a change, add new versions of the stages it touches and a new
  orchestrator version that wires them.

## Evaluating accuracy

"Performance" in this project means how accurately the `necessary` /
`unnecessary` classification (and the checklist items behind it) matches
historical caseworker outcomes.

- [tests/backend/performance_testing.py](tests/backend/performance_testing.py)
  runs an S3 route over `data/emails/<necessary|unnecessary>/<consultation_id>/*.eml`
  and writes `data/end_to_end_results_<timestamp>.csv` with ground truth,
  prediction, errors, `run_id` and the `yes` checklist items. Edit the constants
  at the top (AWS profile, bucket, model config, emails folder) and the
  orchestrator import to choose the route, then run
  `uv run python tests/backend/performance_testing.py`. It makes live calls.
- [tests/backend/rescore_decisions.py](tests/backend/rescore_decisions.py)
  re-applies each decision implementation to downloaded `run.json` files,
  without model or external calls:
  `uv run python tests/backend/rescore_decisions.py <runs directory>`.
- [tests/backend/replay_irz_answers.py](tests/backend/replay_irz_answers.py)
  replays only the IRZ answer model call on stored runs to try another prompt
  or model (see [Spatial screening](#spatial-screening)).
- Local notebooks (for example `notebooks/scoring.ipynb`) compute accuracy,
  precision, recall and a confusion matrix from the results CSVs.

Findings so far are in [Testing Improvements.md](Testing%20Improvements.md)
(failure causes by stage) and
[testing/testing_considerations.md](testing/testing_considerations.md).

## Reviewer app

A Streamlit app in [frontend/app](frontend/app/app.py) for caseworkers to
review the pipeline's results:

- **Consultations:** a filterable list of consultations with their
  recommendation or error.
- **Consultation:** case details, a site map, LPA documents (short-lived S3
  links), IRZ answers and the recommendation, plus a form to record whether the
  reviewer agrees.
- **Dashboard (admins only):** reviews compared with recommendations.

The app reads a PostgreSQL database with three tables: `consultations` (one row
per consultation, its `run.json` in a JSONB `run_json` column), `authentication`
(username, scrypt password hash and `admin` or `user` role) and `reviews`
(written by the app). Loading run records into `consultations` is not part of
this repository.

| Variable | Meaning |
|---|---|
| `DB_HOST`, `DB_NAME`, `DB_USER`, `DB_PASSWORD` | Database connection (required). |
| `DB_PORT` | Defaults to `5432`. |
| `DB_SSLMODE` | Defaults to `verify-full`. |
| `PGSSLROOTCERT` | CA bundle; defaults to `certs/public_bundle_rds_eu-west-2.pem`. |

Document links also need AWS credentials with read access to the run bucket.
Run the app from its folder so its `.streamlit/config.toml` theme is used:

```sh
cd frontend/app
uv run streamlit run app.py
```

It opens on <http://localhost:8501>.

## Deployment

Only the reviewer app is deployed; the pipeline runs from a developer machine.

1. The [Dockerfile](Dockerfile) builds an image containing only `frontend/`
   and the RDS CA bundle (no backend, data or model configs).
2. `uv run python build_push_image_ecr.py` builds a `linux/amd64` image and
   pushes it as `:latest` to the `ai-triage-container-repository` ECR
   repository in `eu-west-2`. It needs Docker running and the AWS CLI, asks for
   an AWS profile and refuses any account other than the expected one. Pushing
   does not update running tasks; redeploy the ECS service.
3. [infra/](infra/) (Terraform) deploys an internal ALB and NLB in front of an
   ECS Fargate service running the image, an optional PostgreSQL RDS instance
   for the app, CloudWatch logs and alarms with SNS alerts, and the adopted
   legacy S3 bucket. Apply `infra/state-backend/` first (state bucket and
   deployer role); `infra/` then uses that S3 backend. Copy
   `terraform.tfvars.example` to `terraform.tfvars` (git-ignored) and fill in
   the VPC, subnets, certificate and alert emails.

## Tests

Run from the repository root. Most tests mock external systems.

```sh
# One module
uv run python -m unittest tests.backend.test_orchestrator -v

# S3 implementations
uv run python -m unittest discover -s tests/backend -p 'test_s3_*.py' -v

# LPA client (offline by default)
uv run python -m unittest tests.backend.test_lpa_client -v

# Frontend
uv run python -m unittest discover -s tests/frontend -v
```

Live polygon checks against real portals (East Devon `26/0652/FUL`,
Southampton `25/01506/FUL`, Dacorum `26/01765/OUT`):

```sh
RUN_LPA_LIVE_TESTS=1 uv run python -m unittest tests.backend.test_lpa_client -k real_applications -v
```

These require a non-empty polygon from each portal; outages fail rather than
skip. Some legacy tests may make real network calls, so check a test module
before running it. `test_auth` and two `test_rds_utils` tests are currently out
of date with the frontend code.

## Component reference

Details of the individual stages and shared utilities, for when you need to
change or run them on their own.

### LLM client

The [LLM client](backend/src/utilities/llm_client.py) is shared by all stages.
It supports Amazon Bedrock (Converse API) and Ollama (OpenAI-compatible Chat
Completions endpoint), selected by the model YAML, so switching provider needs
no code change.

```python
from pathlib import Path

from backend.src.utilities.llm_client import LLMClient

system_prompt = Path(
  "backend/src/spatial_screening/prompts/answer_irz_category_v2.md"
).read_text(encoding="utf-8")

with LLMClient("environment/model_configs/ollama-placeholder.yaml") as client:
    answer = client.generate(
        "Question: ...\nEvidence: ...",
        system_prompt=system_prompt,
    )
    print(answer)
```

The client keeps no chat history; prompt loading and output parsing stay with
the caller. Pass local files with `attachments=[...]` to send them with the
prompt in one request:

- **Bedrock:** JPEG, PNG, GIF and WebP images, plus PDF, CSV, DOC, DOCX, XLS,
  XLSX, HTML, TXT and Markdown documents, subject to the model's support.
  Documents get neutral names (`Attachment 1`, ...) rather than their filenames.
- **Ollama:** JPEG, PNG and WebP images only, with a vision-capable model.
  Render PDFs to images first.

`thinking_level` is only sent when set. On Bedrock it is for Claude models
supporting adaptive thinking and effort; on Ollama it becomes
`reasoning_effort`, which not every server or model honours.

Invalid settings, missing secrets, unsupported or unreadable attachments,
empty, truncated or blocked responses all raise errors rather than returning a
partial answer. Provider errors propagate unchanged.

For Ollama, start the server, pull the model named in the config (for example
`ollama pull llama3.2`) and set `OLLAMA_API_KEY` in `environment/.env`. Any
non-empty value works for a local unauthenticated server. The client loads
`.env` from the folder above the model config; process environment variables
take precedence.

Model output is parsed with
[llm_json_parser.py](backend/src/utilities/llm_json_parser.py), which accepts
one enclosing Markdown JSON fence.

### Document parser

The [document parser](backend/src/utilities/document_parser.py) extracts text
from PDF, DOCX, XLSX, DOC (via `antiword`) and RTF files and renders PDF pages to PNG
with `pypdfium2`. It does no OCR, so pages without embedded text (scans,
drawings) only produce an image. It also converts DOC, DOCX and RTF to PDF with
LibreOffice when available.

```python
from backend.src.utilities.document_parser import parse_pdf

pages = parse_pdf("application.pdf", "rendered-pages", dpi=150)
for page in pages:
    print(page.page_number, page.text, page.image_path)
```

Existing output images are never overwritten, so use a new output directory
for each run. Missing, invalid or password-protected PDFs raise.

### Case intake

[s3_case_intake_v1.py](backend/src/case_intake/implementations/s3_case_intake_v1.py)
(`execute_case_intake_stage`) is used by every S3 route:

1. [email_parser.py](backend/src/case_intake/tools/email_parser.py) parses the
   `.eml` or `.msg`, including nested emails, and uploads the email and its
   attachments to S3.
2. [email_extractor.py](backend/src/case_intake/tools/email_extractor.py) sends
   the email text plus PDF page text and images to one model call with the
   route's `case_intake_extraction_v<N>.md` prompt. Attachments whose filenames
   contain `checklist`, `response` or `annex` are skipped so that earlier
   responses cannot leak into the result.
3. [lpa_website_post_processing.py](backend/src/case_intake/tools/lpa_website_post_processing.py)
   corrects the LPA website against
   `data/lpa_websites_post_processing_lookup.xlsx` with a model call.

Each extracted field is a Field object (`value`, `status`, `confidence`,
`reason`, `evidence`). `lpa_reference_id` and `lpa_website` must have status
`stated`. A stated `consultation_date` (`YYYY-MM-DD`, `YYYY/MM/DD`,
`DD/MM/YYYY` or `DD-MM-YYYY`) is passed on as `ignore_after`, so documents
published after the consultation are ignored. Signals are `yes`, `no_signal` or
`unclear`; the deciding checklist items accept only `yes` or `no_signal`, so an
`unclear` deciding signal fails the decision stage.

### Document screening

Three implementations share the
[LPA client](backend/src/document_screening/tools/lpa_client.py) and the same
findings format:

| Implementation | Used by | Approach |
|---|---|---|
| [s3_document_screening_v2](backend/src/document_screening/implementations/s3_document_screening_v2.py) | All S3 routes | Rule and model prioritization, batched pre-screening, one consolidation call; artifacts stored in S3 |
| [document_agent](backend/src/document_screening/implementations/document_agent.py) | Local orchestrator | Downloads every document and sends all text and page images in one call |
| [prioritized_document_agent](backend/src/document_screening/implementations/prioritized_document_agent.py), [s3_document_screening_v1](backend/src/document_screening/implementations/s3_document_screening_v1.py) | No route | Earlier variants kept for comparison |

**LPA retrieval.** `PublicAccessClient` supports Idox Public Access portals
only. It searches for the reference (simple search, then Advanced Search),
reads the summary, further information and document list, and fetches the site
polygon (ArcGIS layer, then WFS). A results list instead of a single
application, or a missing documents table, raises. Documents published after
`ignore_after` are dropped; same-day and undated documents are kept.

**S3 pipeline** (`run_s3_document_screening`):

1. Regex rules in
   [document_screening.yaml](environment/configs/document_screening.yaml) mark
   documents `must` (`must_document_patterns`, matched on type and description)
   or `skip` (`skip_document_type_patterns`, matched on type); `must` wins.
2. A model ranks the remaining documents with
   [prioritize_documents_v1.md](backend/src/document_screening/prompts/prioritize_documents_v1.md)
   (at most 10 `must`). Missing, repeated or invented IDs in the ranking become
   `prioritization_warnings` rather than errors.
3. `must` documents (and `maybe` documents if `include_maybe`) are downloaded,
   `max_concurrent_downloads` at a time.
4. Text is extracted and cleaned. Page images are only sent when
   `include_attachments` is true (currently false), so drawings and scanned
   pages are not seen by the model; this is recorded as a warning.
5. Documents are grouped into batches (`pre_screening_batch_size`,
   `max_pre_screening_batch_characters`; larger documents are split) and
   pre-screened concurrently with `screen_documents_v<N>.md`. These outputs
   are stored but not validated.
6. One consolidation call
   ([consolidate_findings_v1.md](backend/src/document_screening/prompts/consolidate_findings_v1.md))
   merges the batch outputs into validated findings.

```python
from backend.src.document_screening.implementations.s3_document_screening_v2 import (
    run_s3_document_screening,
)
from backend.src.utilities.s3_utils import create_s3_client

result = run_s3_document_screening(
    "25/03341/CDPN",
    "https://planningapps.sheffield.gov.uk/online-applications/",
    # One path for all three calls, or a prioritization/pre_screening/screening mapping.
    "environment/model_configs/your-model-config.yaml",
    bucket="my-consultation-bucket",
    prefix="consultations/example/run-001/document_screening",
    s3_client=create_s3_client(region="eu-west-2", profile_name="my-profile"),
)
print(result["final_output"])
```

**Output.** `final_output` is the LPA metadata merged with the findings and a
standard `polygon` object; it is the only part passed to spatial screening.
The findings cover consultation-type signals, location, site and surroundings,
scale and type of development (13 fields mirroring the IRZ development types),
agricultural land, assessments, limitations and notes. Validation is strict
only for the three signals the decision uses (amendment and the two
minerals/waste signals); other gaps are recorded in `screening_completeness`.
The rest of the result (sources, prioritization, pre-screening, models, token
usage) is run provenance.

**Polygon inference.** When the portal has no polygon, a square is centred on
stated medium- or high-confidence British National Grid coordinates, sized from
a stated site area (confidence medium) or `default_polygon_area_square_metres`
(confidence low). Addresses are not geocoded.

**Storage.** Under the prefix the stage stores the metadata, downloaded
documents, rendered pages, model responses, the run record and the final
output; `result["storage"]["objects"]` maps each artifact to its S3 location.
Processing uses temporary local disk. If screening fails, files generated so
far are uploaded on a best-effort basis; there is no rollback.

**Council request pacing.** The `lpa` section of `document_screening.yaml`
controls how the client paces requests to council websites. Exported
`LPA_<SETTING>` environment variables (for example `LPA_MAX_RETRIES`) override
it.

| Setting | Meaning |
|---|---|
| `request_interval_seconds` | Minimum gap between requests; `0` disables it. |
| `refresh_session_on_429` | On HTTP 429, wait `session_refresh_wait_seconds` (or a longer `Retry-After`), start a new session and retry, up to `max_session_refreshes` times. |
| `max_retries`, `retry_increment_seconds` | Same-session retries used when session refresh is off; the wait grows by the increment on each 429. |
| `max_wait_seconds` | A required wait longer than this raises instead of waiting. |

Other HTTP errors are fatal, apart from one re-discovery attempt for a
document that returns 404.

### Spatial screening

Spatial screening takes the site polygon from document screening and:

1. Runs local GIS checks ([geospatial.py](backend/src/spatial_screening/tools/geospatial.py)):
   urban or rural from OS Open Built Up Areas coverage against
   `urban_built_up_coverage_threshold_percent`; overlap in hectares with BMV
   land (features with `CAT2` 1, 2 or 3); and intersection with protected
   landscape IRZs. Touching a boundary can give `intersects: true` with 0 ha.
2. Sends the polygon to the internal IRZ endpoint
   ([internal_irz_client.py](backend/src/spatial_screening/tools/internal_irz_client.py))
   and maps the returned 13-digit IRZ codes through
   [irz_code_table.csv](data/irz_code_table.csv). For each of the 13
   development categories the model is offered the lowest non-zero option
   across the returned codes, or `0` (not applicable). All-zero IRZ records are
   matched to the strategic solution paragraphs in `data/ss_paragraphs.jsonl`.
3. Makes one model call with the categories, the full case intake, the
   document `final_output`, the settlement type and the BMV overlap, and
   strictly validates the answers. Low-confidence answers or incomplete
   development fields set `human_review_required`.

| Implementation | Used by | Prompt |
|---|---|---|
| [irz_code_agent](backend/src/spatial_screening/implementations/irz_code_agent.py) | Local orchestrator | `answer_irz_category_v2` |
| [s3_spatial_screening_v1](backend/src/spatial_screening/implementations/s3_spatial_screening_v1.py) | `s3_v1` | `answer_irz_category_v1` (no BMV overlap in the context) |
| [s3_spatial_screening_v2](backend/src/spatial_screening/implementations/s3_spatial_screening_v2.py) | `s3_v2` | `answer_irz_category_v2` |
| [s3_spatial_screening_v3](backend/src/spatial_screening/implementations/s3_spatial_screening_v3.py) | `s3_v3`, `s3_v4` | `answer_irz_category_v3`: also asks whether each strategic solution applies (`strategic_solution_answers`) |
| [spatial_agent](backend/src/spatial_screening/implementations/spatial_agent.py) | No route | Older variant that scrapes IRZ questions |

The S3 versions write `<prefix>/spatial_screening.json`; if screening fails,
nothing is uploaded. `external_irz_client.py` (public IRZ OGC API) and
`internal_irz_client_wms.py` are alternative clients not used by any
implementation.

```python
from backend.src.spatial_screening.implementations.s3_spatial_screening_v3 import (
    run_s3_spatial_screening,
)

result = run_s3_spatial_screening(
    polygon,
    {"case_data": case_intake, "document_screening": document_final_output},
    "/absolute/path/to/model.yaml",
    bucket="my-consultation-bucket",
    prefix="consultations/example/run-001/spatial_screening",
)
print(result["answers"], result["human_review_required"])
```

To try a prompt or model on stored runs without the IRZ endpoint, LPA or
document calls, download the `run.json` files and run:

```sh
uv run python tests/backend/replay_irz_answers.py <runs directory> <output directory> [--model-config <yaml>] [--route s3_v2|s3_v3]
```

This makes one live model call per run and scores the new answers with that
route's decision rules.

### Decision

The decision rules are deterministic (see [Decision checklist](#decision-checklist)).
The S3 versions write `<prefix>/decision.json`.

- [decision_module.py](backend/src/decision/implementations/decision_module.py)
  (local orchestrator) and [s3_decision_v1.py](backend/src/decision/implementations/s3_decision_v1.py):
  every checklist item 1b-1k decides the classification
  ([decision.py](backend/src/decision/tools/decision.py)).
- [s3_decision_v2.py](backend/src/decision/implementations/s3_decision_v2.py): amendment (1c),
  conditions (1d) and pre-application (1e) are returned under `flags` and do not affect
  `classification` or `confidence`. Flags also accept an `unclear` signal.
- [s3_decision_v3.py](backend/src/decision/implementations/s3_decision_v3.py): v2 with strategic
  solutions counted under 1k: 1k is `yes` when any IRZ category answer is above zero or any strategic
  solution applies. It requires `spatial_screening.strategic_solution_answers` (an empty list when
  there are none).
- [s3_decision_v4.py](backend/src/decision/implementations/s3_decision_v4.py): the v3 rules, then
  one model call ([review_decision_v1.md](backend/src/decision/prompts/review_decision_v1.md)) given
  the proposal summary and the rule decision. It adds `reason` (at most two sentences explaining the
  rule decision), `opinion` (`agreement`: `agree`, `disagree` or `uncertain`, plus a 2-5 sentence
  `commentary`; advisory only) and `review_model`. The classification is never taken from the model.
  If the call or validation fails, `reason` and `opinion` are null, `review_error` says why, the raw
  response (if any) is uploaded as `decision-review-response.txt`, and the rule decision is still
  stored. The model is set by `model_configs.decision` in
  [orchestrator.yaml](environment/configs/orchestrator.yaml).

In every version, the 1j and 1k reasons name each IRZ category or strategic
solution with its value, option text and confidence, and their evidence
entries carry a `finding` label. Evidence otherwise keeps the shape of the
stage it came from.

To compare the decision implementations on stored runs without model or
external calls, run `uv run python tests/backend/rescore_decisions.py <runs directory>`.
v3 is included when every run has strategic solution answers.
