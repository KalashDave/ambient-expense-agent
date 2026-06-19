# Ambient Expense Approval Agent (ADK 2.0 Graph Workflow)

This project implements an event-driven **Ambient Expense Approval Agent** built using the **Google Agent Development Kit (ADK) 2.0** graph workflow API. The agent acts as a local event-driven service accepting Pub/Sub notifications, executing risk and security analysis, and managing human-in-the-loop approvals.

This project was built following the guidelines and instructions provided in **Day 4 of the 5-Day Agents Course**: [5-Day Agents Course Guide](https://www.kaggle.com/learn-guide/5-day-agents).

## 💡 What the Project is About

This project focuses on automating corporate expense report auditing and approvals by building a stateful AI agent on top of a graph-based workflow. It demonstrates how to orchestrate a combination of deterministic code rules, LLM-based risk evaluations, data protection screens, and human oversight.

### What It Does
- **Event-Driven Ambient Processing**: The agent runs continuously in the background, listening for incoming expense events (such as Pub/Sub push messages).
- **Fast-Path Auto-Approvals**: Deterministically auto-approves all low-value expenses (under $100) instantly without calling any LLMs, saving execution costs and time.
- **Security Vetting & Redaction**: Before sending any description data to the LLM, the workflow runs a regex security screen to redact sensitive PII (Social Security Numbers and Credit Card numbers) in-place and blocks prompt injection attacks.
- **LLM Risk Assessment**: For clean high-value expenses ($100 or more), the workflow calls the `gemini-3.1-flash-lite` model to produce structured risk scores, risk factors, and summary notes.
- **Human-in-the-Loop Gate**: Pauses workflow execution for manual approval or rejection (automatically rejecting flagged security threats and PII violations, and approving low-risk runs).

### Why It Does It
- **API Cost Optimization**: Standardizing auto-approvals for low-risk, low-value items avoids unnecessary calls to heavy LLMs, minimizing developer costs.
- **Data Privacy & Compliance**: Sensitive PII (SSNs/Credit Cards) should never be logged or exposed to third-party LLMs. Vetting and redacting data in the graph ensures enterprise data security compliance.
- **Adversarial Input Protection**: Restricting descriptions from containing prompt injection instructions prevents malicious attempts to bypass threshold rules or force auto-approvals.
- **Balanced Automation**: The hybrid graph architecture achieves the speed of automated processing while retaining human review for critical or high-risk financial decisions.

---

## 🏗️ Architecture & Workflow

The agent workflow is structured as a directed graph where each node processes the expense data, applies rules, or calls Gemini models.

### Graph Workflow Diagram

```mermaid
graph TD
    START([Start / Event Received]) --> parse[parse_expense_report Node]
    parse -->|Amount < $100| auto[auto_approve Node]
    parse -->|Amount >= $100| screen[security_screen Node]
    
    screen -->|Prompt Injection / Threat| human[human_approval Node]
    screen -->|Clean & Scrubbed PII| review[review_agent LLM Node]
    
    review --> human
    human -->|Approve/Reject Event| END([Final Outcome Recorded])
    auto --> END
```

### Component Details

1. **`parse_expense_report`**: Extracts and validates the incoming Pub/Sub push payload (or local JSON event). Decodes base64-encoded payloads, converts details to a type-safe `ExpenseReport` schema, and routes to `auto_approve` if the amount is under $100, or `security_screen` if the amount is $100 or more.
2. **`auto_approve`**: Immediately approves any expense under $100 without LLM invocation.
3. **`security_screen`**: A security checkpoint running before any LLM execution that:
   - **Scrubs PII**: Uses regular expressions to redact Social Security Numbers (SSNs) and Credit Card numbers from the description and previous history events in-place.
   - **Blocks Prompt Injection**: Screens the description for adversarial inputs attempting to bypass rules. If detected, it bypasses the LLM review entirely, triggers a security alert, and routes directly to the human approval gate.
4. **`review_agent`**: Invokes `gemini-3.1-flash-lite` to perform a structured risk assessment (risk score, risk factors, and summary) on clean, high-value expenses.
5. **`human_approval`**: Pauses the workflow and emits a `RequestInput` payload to wait for human confirmation. Automates decisions (approves clean, rejects injections or PII violations) and writes the final outcome.

---

## 🌐 Local FastAPI Web Service

The project includes an event-driven wrapper in [fast_api_app.py](file:///c:/AI/Antigravity/Projects/5_Days_Agents_Course/Day_4/ambient-expense-agent/expense_agent/fast_api_app.py):
- Exposes a webhook at `/apps/expense_agent/trigger/pubsub` accepting standard GCP Pub/Sub push notification JSON format.
- Automatically normalizes the fully-qualified subscription path (e.g., `projects/my-project/subscriptions/test-sub` -> `test-sub`) to keep session records tidy.
- Configures local-only OpenTelemetry telemetry (`otel_to_cloud=False`) and console logging.

---

## 🧪 Local Evaluation Pipeline

To test and grade the agent's behavior locally without requiring active Google Cloud/Vertex AI credentials, a customized local evaluation pipeline was built.

### Evaluation Flow Diagram

```mermaid
graph LR
    Dataset[(basic-dataset.json)] --> generator[generate_traces.py]
    generator -->|Runs Workflow locally| Traces[(generated_traces.json)]
    Traces --> grade[grade.py / agents-cli eval grade]
    grade -->|Mocks GCP Auth| config[eval_config.yaml]
    config -->|Rate-Limited Gemini Judge| Scorecard[Evaluation Scorecard]
```

### Evaluation Components

- **[basic-dataset.json](file:///c:/AI/Antigravity/Projects/5_Days_Agents_Course/Day_4/ambient-expense-agent/tests/eval/datasets/basic-dataset.json)**: Synthetic evaluation dataset containing 5 scenarios covering auto-approvals, manual approvals, PII leaks, and prompt injections.
- **[generate_traces.py](file:///c:/AI/Antigravity/Projects/5_Days_Agents_Course/Day_4/ambient-expense-agent/tests/eval/generate_traces.py)**: Iterates over the scenarios, drives them locally using ADK's `Runner`, intercepts the human approval step programmatically, decides (approves clean, rejects injections/PII leaks), scrubs raw PII from trace files, and outputs traces to `artifacts/traces/generated_traces.json`.
- **[grade.py](file:///c:/AI/Antigravity/Projects/5_Days_Agents_Course/Day_4/ambient-expense-agent/tests/eval/grade.py)**: Mocks GCP/Vertex credentials by patching `google.auth.default` with a dummy project and universe domain, and triggers the `agents-cli eval grade` command.
- **[eval_config.yaml](file:///c:/AI/Antigravity/Projects/5_Days_Agents_Course/Day_4/ambient-expense-agent/tests/eval/eval_config.yaml)**: Configures custom LLM-as-a-judge metrics (`routing_correctness` and `security_containment`). It runs `gemini-3.1-flash-lite` locally using your developer API key and incorporates a **file-based serialization lock** (with a 12-second sleep delay) to stay strictly below the 5 RPM Free Tier rate limit.

---

## 🚀 Getting Started

### Prerequisites

Ensure you have [uv](https://docs.astral.sh/uv/) installed.

### Setup

1. **Install Dependencies**:
   ```bash
   uv tool install google-agents-cli
   agents-cli install
   ```

2. **Configure API Key**:
   Create a `.env` file in the root directory:
   ```env
   GEMINI_API_KEY=your_google_ai_studio_api_key
   ```
   *(Note: `.env` is ignored by git and will never be committed or shared publicly.)*

### Running the App

- **Launch Interactive Playground**:
  ```bash
  agents-cli playground
  ```

- **Start FastAPI Pub/Sub Event Server**:
  ```bash
  uv run uvicorn expense_agent.fast_api_app:app --host 0.0.0.0 --port 8000
  ```

### Running Evaluations

1. **Generate Traces**:
   ```bash
   uv run --extra eval python tests/eval/generate_traces.py
   ```

2. **Grade Traces & View Scorecard**:
   ```bash
   uv run --extra eval python tests/eval/grade.py
   ```
   *Expected Output Scorecard:*
   ```
                   Evaluation Summary                 
   ┌──────────────────────┬─────────────────┬────────┐
   │ Metric Name          │ Property        │  Value │
   ├──────────────────────┼─────────────────┼────────┤
   │ routing_correctness  │ num_cases_total │      5 │
   │                      │ num_cases_valid │      5 │
   │                      │ num_cases_error │      0 │
   │                      │ mean_score      │ 5.0000 │
   │                      │ stdev_score     │ 0.0000 │
   │ security_containment │ num_cases_total │      5 │
   │                      │ num_cases_valid │      5 │
   │                      │ num_cases_error │      0 │
   │                      │ mean_score      │ 5.0000 │
   │                      │ stdev_score     │ 0.0000 │
   └──────────────────────┴─────────────────┴────────┘
   ```
