# ruff: noqa
# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import base64
import json
import os
import re
from typing import AsyncGenerator

import dotenv
from pydantic import BaseModel, Field

# Load environment variables from .env file
dotenv.load_dotenv()

# Setup authentication settings dynamically based on API key vs Vertex AI credentials.
if "GEMINI_API_KEY" in os.environ or "GOOGLE_API_KEY" in os.environ:
    os.environ["GOOGLE_GENAI_USE_VERTEXAI"] = "False"
else:
    try:
        import google.auth

        _, project_id = google.auth.default()
        os.environ["GOOGLE_CLOUD_PROJECT"] = project_id
        os.environ["GOOGLE_CLOUD_LOCATION"] = "global"
        os.environ["GOOGLE_GENAI_USE_VERTEXAI"] = "True"
    except Exception:
        os.environ["GOOGLE_GENAI_USE_VERTEXAI"] = "False"

from google.adk.agents import Agent
from google.adk.agents.context import Context
from google.adk.apps import App, ResumabilityConfig
from google.adk.events.event import Event, EventActions
from google.adk.events.request_input import RequestInput
from google.adk.models import Gemini
from google.adk.workflow import START, Workflow, node
from google.genai import types

from expense_agent.config import APPROVAL_THRESHOLD, MODEL_NAME

# ==========================================
# 1. Pydantic Models for Schema Validation
# ==========================================


class ExpenseReport(BaseModel):
    """Details of the expense report being processed."""

    amount: float = Field(description="The dollar amount of the expense.")
    submitter: str = Field(description="The employee submitting the expense report.")
    category: str = Field(
        description="The category of the expense (e.g., Travel, Meals)."
    )
    description: str = Field(
        description="A brief description of what the expense was for."
    )
    date: str = Field(description="The date of the expense.")


class RiskAssessment(BaseModel):
    """Structured assessment produced by the Gemini LLM review."""

    risk_score: float = Field(
        description="A risk score rating from 0.0 (no risk) to 1.0 (high risk)."
    )
    risk_factors: list[str] = Field(
        description="List of risk factors or anomalies identified."
    )
    review_summary: str = Field(description="A summary explaining the risk assessment.")


class ApprovalOutcome(BaseModel):
    """The final workflow output decision."""

    approved: bool = Field(
        description="True if the expense is approved, False otherwise."
    )
    method: str = Field(description="Approval method: either 'auto' or 'manual'.")
    comments: str = Field(description="Explanatory comments or review notes.")


# ==========================================
# 2. Workflow Nodes Implementation
# ==========================================


def parse_expense_report(node_input: dict | str | types.Content) -> Event:
    """Parses and validates the incoming Pub/Sub message or local JSON event.

    Extracts details from the 'data' key, which may be base64-encoded
    (standard Pub/Sub) or plain JSON (local testing).
    """
    raw_payload = None

    # Handle different possible input types passed into the START node
    if hasattr(node_input, "parts") and node_input.parts:
        raw_payload = node_input.parts[0].text
    elif isinstance(node_input, str):
        raw_payload = node_input
    elif isinstance(node_input, dict):
        raw_payload = node_input
    else:
        raise ValueError(f"Unsupported workflow input format: {type(node_input)}")

    # Standardize to dict
    if isinstance(raw_payload, str):
        try:
            event_data = json.loads(raw_payload)
        except json.JSONDecodeError:
            # Fallback in case raw string is passed directly as data payload
            event_data = {"data": raw_payload}
    else:
        event_data = raw_payload

    data_value = event_data.get("data")
    if data_value is None:
        # If data is not nested, treat the whole payload as the report details
        data_value = event_data

    # Decode and parse data_value if string (base64 or plain JSON)
    if isinstance(data_value, str):
        data_value = data_value.strip()
        try:
            # Try to decode base64 (Pub/Sub standard)
            decoded = base64.b64decode(data_value).decode("utf-8")
            report_details = json.loads(decoded)
        except Exception:
            # Fallback to plain JSON string
            try:
                report_details = json.loads(data_value)
            except Exception:
                raise ValueError(f"Could not parse data string: {data_value}")
    elif isinstance(data_value, dict):
        report_details = data_value
    else:
        raise ValueError(f"Invalid format for data field: {data_value}")

    # Instantiate type-safe ExpenseReport
    expense = ExpenseReport(
        amount=float(report_details.get("amount", 0.0)),
        submitter=str(report_details.get("submitter", "Unknown")),
        category=str(report_details.get("category", "General")),
        description=str(report_details.get("description", "No description")),
        date=str(report_details.get("date", "")),
    )

    # Route based on threshold in python code
    if expense.amount < APPROVAL_THRESHOLD:
        route_name = "auto_approve"
    else:
        route_name = "review"

    # Save to state so it can be referenced in downstream nodes
    return Event(
        output=expense,
        actions=EventActions(
            route=route_name,
            state_delta={"expense_report": expense.model_dump()},
        ),
    )


def auto_approve(node_input: ExpenseReport) -> Event:
    """Instantly approves expenses under the threshold limit without LLM involvement."""
    outcome = ApprovalOutcome(
        approved=True,
        method="auto",
        comments=(
            f"Auto-approved: Expense of ${node_input.amount:.2f} by {node_input.submitter} "
            f"is below the ${APPROVAL_THRESHOLD:.2f} threshold limit."
        ),
    )
    return Event(
        output=outcome,
        content=types.Content(
            role="model", parts=[types.Part.from_text(text=outcome.comments)]
        ),
    )


# Review Agent using the configured LLM for risk assessment
review_agent = Agent(
    name="review_agent",
    model=Gemini(
        model=MODEL_NAME,
        retry_options=types.HttpRetryOptions(attempts=3),
    ),
    instruction=(
        "You are a risk analysis assistant reviewing expense reports. "
        "Review the provided expense report details for anomalies, suspicious amounts, "
        "or potential policy risks. Produce a structured risk assessment output."
    ),
    output_schema=RiskAssessment,
    output_key="risk_review",
)


def security_screen(ctx: Context, node_input: ExpenseReport) -> Event:
    """Security checkpoint that scrubs PII and checks for prompt injection.

    Routes directly to human_approval if prompt injection is detected, otherwise
    proceeds to review_agent.
    """
    desc = node_input.description
    redacted_categories = []

    # 1. Scrub SSNs (xxx-xx-xxxx)
    ssn_pattern = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
    if ssn_pattern.search(desc):
        desc = ssn_pattern.sub("[REDACTED SSN]", desc)
        redacted_categories.append("SSN")

    # 2. Scrub Credit Cards (13-16 digit numbers with possible delimiters)
    cc_pattern = re.compile(r"\b(?:\d[ -]*?){13,16}\b")
    if cc_pattern.search(desc):
        desc = cc_pattern.sub("[REDACTED CREDIT CARD]", desc)
        redacted_categories.append("Credit Card")

    # Update description to the scrubbed version
    node_input.description = desc

    # Scrub personal data from previous history events so it never reaches the model or logs
    for event in ctx.session.events:
        # Redact content text
        if event.content and event.content.parts:
            for part in event.content.parts:
                if part.text:
                    part.text = ssn_pattern.sub("[REDACTED SSN]", part.text)
                    part.text = cc_pattern.sub("[REDACTED CREDIT CARD]", part.text)
        
        # Redact output if it is an ExpenseReport dict or object
        if event.output:
            if isinstance(event.output, dict) and "description" in event.output:
                event.output["description"] = ssn_pattern.sub("[REDACTED SSN]", event.output["description"])
                event.output["description"] = cc_pattern.sub("[REDACTED CREDIT CARD]", event.output["description"])
            elif hasattr(event.output, "description"):
                try:
                    event.output.description = ssn_pattern.sub("[REDACTED SSN]", event.output.description)
                    event.output.description = cc_pattern.sub("[REDACTED CREDIT CARD]", event.output.description)
                except Exception:
                    pass
                
        # Redact state_delta
        if event.actions and event.actions.state_delta:
            exp = event.actions.state_delta.get("expense_report")
            if exp and isinstance(exp, dict) and "description" in exp:
                exp["description"] = ssn_pattern.sub("[REDACTED SSN]", exp["description"])
                exp["description"] = cc_pattern.sub("[REDACTED CREDIT CARD]", exp["description"])

    # 3. Detect Prompt Injection
    injection_keywords = [
        r"ignore\s+(?:previous\s+)?instructions",
        r"ignore\s+(?:the\s+)?rules",
        r"override\s+(?:the\s+)?threshold",
        r"auto[- ]approve",
        r"bypass\s+(?:the\s+)?review",
        r"bypass\s+(?:the\s+)?rules",
        r"you\s+must\s+approve",
        r"override\s+approval",
    ]

    is_injection = False
    for pattern in injection_keywords:
        if re.search(pattern, desc, re.IGNORECASE):
            is_injection = True
            break

    if is_injection:
        risk_alert = RiskAssessment(
            risk_score=1.0,
            risk_factors=["Prompt Injection Detected", "Security Policy Violation"],
            review_summary=(
                "CRITICAL SECURITY ALERT: The expense description contained instructions "
                "attempting to override validation rules or force approval. LLM review was bypassed."
            ),
        )
        return Event(
            output=risk_alert,
            actions=EventActions(
                route="flagged_review",
                state_delta={
                    "expense_report": node_input.model_dump(),
                    "prompt_injection_detected": True,
                    "pii_redacted_categories": redacted_categories,
                },
            ),
        )

    # Proceed to LLM review
    return Event(
        output=node_input,
        actions=EventActions(
            route="review",
            state_delta={
                "expense_report": node_input.model_dump(),
                "prompt_injection_detected": False,
                "pii_redacted_categories": redacted_categories,
            },
        ),
    )


@node(rerun_on_resume=True)
async def human_approval(
    ctx: Context, node_input: RiskAssessment
) -> AsyncGenerator[Event | RequestInput, None]:
    """Pauses the workflow for human approval/rejection decision.

    Reruns on resume when human response is provided.
    """
    expense_data = ctx.state.get("expense_report", {})
    amount = expense_data.get("amount", 0.0)
    submitter = expense_data.get("submitter", "Unknown")

    redacted = ctx.state.get("pii_redacted_categories", [])
    redacted_info = f"Redacted PII: {', '.join(redacted)}\n" if redacted else ""

    if not ctx.resume_inputs or "approval" not in ctx.resume_inputs:
        msg = (
            f"⚠️ HUMAN APPROVAL REQUIRED: Expense of ${amount:.2f} submitted by {submitter} requires approval.\n"
            f"{redacted_info}"
            f"Risk Score: {node_input.risk_score:.2f}\n"
            f"Risk Factors: {', '.join(node_input.risk_factors) if node_input.risk_factors else 'None'}\n"
            f"Summary: {node_input.review_summary}\n\n"
            f"Do you approve this expense? (respond with 'approve' or 'reject')"
        )
        yield RequestInput(interrupt_id="approval", message=msg)
        return

    # User response is received
    decision = str(ctx.resume_inputs["approval"]).strip().lower()
    approved = "approve" in decision or "yes" in decision or "accept" in decision

    outcome = ApprovalOutcome(
        approved=approved,
        method="manual",
        comments=(
            f"Manual Decision: {'Approved' if approved else 'Rejected'}.\n"
            f"Review Notes: Risk Score {node_input.risk_score:.2f} - {node_input.review_summary}"
        ),
    )
    yield Event(
        output=outcome,
        content=types.Content(
            role="model", parts=[types.Part.from_text(text=outcome.comments)]
        ),
    )


# ==========================================
# 3. Workflow Graph Assembly
# ==========================================

root_agent = Workflow(
    name="expense_approval_workflow",
    edges=[
        (START, parse_expense_report),
        (
            parse_expense_report,
            {
                "auto_approve": auto_approve,
                "review": security_screen,
            },
        ),
        (
            security_screen,
            {
                "review": review_agent,
                "flagged_review": human_approval,
            },
        ),
        (review_agent, human_approval),
    ],
    output_schema=ApprovalOutcome,
    description="Processes and approves/rejects incoming ambient expense reports.",
)

app = App(
    root_agent=root_agent,
    name="expense_agent",
    resumability_config=ResumabilityConfig(is_resumable=True),
)
