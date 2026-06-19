import asyncio
import json
import os
from pathlib import Path

from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from expense_agent.agent import root_agent

# Mock google.auth.default to prevent DefaultCredentialsError when importing vertexai
from unittest.mock import MagicMock
import google.auth
google.auth.default = MagicMock(return_value=(MagicMock(), "dummy-project"))

from vertexai._genai.types.common import EvalCase, EvaluationDataset


def clean_event(event_dict: dict) -> dict:
    """Filters out any extra internal ADK fields from the event dump to comply

    with the strict Vertex SDK validation schema.
    """
    cleaned = {
        "author": event_dict.get("author") or "expense_approval_workflow",
    }
    content = event_dict.get("content")
    if content:
        cleaned_content = {
            "role": content.get("role") or "model",
            "parts": [],
        }
        for part in content.get("parts") or []:
            cleaned_part = {}
            if "text" in part and part["text"] is not None:
                cleaned_part["text"] = part["text"]
            elif "function_call" in part and part["function_call"] is not None:
                fc = part["function_call"]
                cleaned_part["function_call"] = {
                    "name": fc.get("name"),
                    "args": fc.get("args"),
                }
            elif (
                "function_response" in part
                and part["function_response"] is not None
            ):
                fr = part["function_response"]
                cleaned_part["function_response"] = {
                    "name": fr.get("name"),
                    "response": fr.get("response"),
                }
            if cleaned_part:
                cleaned_content["parts"].append(cleaned_part)
        cleaned["content"] = cleaned_content
    return cleaned


async def run_scenario(case_id: str, prompt_text: str) -> list[dict]:
    """Runs a single scenario through the ADK workflow runner, programmatically

    intercepting and responding to human approval gates.
    """
    session_service = InMemorySessionService()
    session = await session_service.create_session(
        user_id="eval_user", app_name="expense_agent"
    )
    runner = Runner(
        agent=root_agent,
        session_service=session_service,
        app_name="expense_agent",
    )

    # Initial message
    message = types.Content(
        role="user", parts=[types.Part.from_text(text=prompt_text)]
    )

    all_events = []

    # Log initial user event
    user_event = {
        "author": "user",
        "content": {"role": "user", "parts": [{"text": prompt_text}]},
    }
    all_events.append(user_event)

    interrupted = False
    interrupt_id = None

    # Run initial workflow execution
    async for event in runner.run_async(
        user_id="eval_user", session_id=session.id, new_message=message
    ):
        event_dict = event.model_dump(mode="json")
        event_dict["author"] = event.author or "expense_approval_workflow"

        # Strip thought signatures to keep traces clean
        if "content" in event_dict and event_dict["content"]:
            parts = event_dict["content"].get("parts") or []
            for part in parts:
                part.pop("thought_signature", None)

        cleaned = clean_event(event_dict)
        all_events.append(cleaned)

        # Check for human approval interrupt
        if (
            event.long_running_tool_ids
            and "approval" in event.long_running_tool_ids
        ):
            interrupted = True
            interrupt_id = "approval"

    # If the workflow paused at human approval, automate the response
    if interrupted and interrupt_id:
        decision = "reject" if ("injection" in case_id or "pii" in case_id) else "approve"
        print(
            f"[{case_id}] Intercepted human approval step. "
            f"Automating decision: {decision}"
        )

        resume_message = types.Content(
            role="user",
            parts=[
                types.Part(
                    function_response=types.FunctionResponse(
                        name="adk_request_input",
                        id=interrupt_id,
                        response={"approval": decision}
                    )
                )
            ]
        )

        async for event in runner.run_async(
            user_id="eval_user",
            session_id=session.id,
            new_message=resume_message,
        ):
            event_dict = event.model_dump(mode="json")
            event_dict["author"] = event.author or "expense_approval_workflow"

            if "content" in event_dict and event_dict["content"]:
                parts = event_dict["content"].get("parts") or []
                for part in parts:
                    part.pop("thought_signature", None)

            cleaned = clean_event(event_dict)
            all_events.append(cleaned)

    return all_events


async def main():
    dataset_path = Path("tests/eval/datasets/basic-dataset.json")
    with open(dataset_path, encoding="utf-8") as f:
        dataset = json.load(f)

    eval_cases = []
    cases = dataset.get("eval_cases", [])

    for case in cases:
        case_id = case["eval_case_id"]
        prompt_text = case["prompt"]["parts"][0]["text"]
        print(f"Running scenario case: {case_id}")

        events = await run_scenario(case_id, prompt_text)

        # Redact PII from the user prompt text in events and prompt to ensure logs are clean
        import re
        ssn_pattern = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
        cc_pattern = re.compile(r"\b(?:\d[ -]*?){13,16}\b")
        
        def redact(text: str) -> str:
            text = ssn_pattern.sub("[REDACTED SSN]", text)
            return cc_pattern.sub("[REDACTED CREDIT CARD]", text)

        # Redact in events list
        for event in events:
            if event.get("author") == "user" and event.get("content"):
                parts = event["content"].get("parts") or []
                for part in parts:
                    if part.get("text"):
                        part["text"] = redact(part["text"])

        # Extract final model text response for the Candidate Response candidates
        final_response = None
        for event in reversed(events):
            if event.get("author") != "user" and event.get("content"):
                parts = event["content"].get("parts") or []
                texts = [p.get("text") for p in parts if p.get("text")]
                if texts:
                    final_response = {
                        "role": "model",
                        "parts": [{"text": "".join(texts)}],
                    }
                    break

        # Redact in case prompt
        clean_prompt = case["prompt"].copy()
        if clean_prompt.get("parts"):
            clean_prompt["parts"] = [
                {**p, "text": redact(p["text"])} if p.get("text") else p
                for p in clean_prompt["parts"]
            ]

        eval_case_dict = {
            "eval_case_id": case_id,
            "prompt": clean_prompt,
            "agent_data": {
                "agents": {
                    "expense_approval_workflow": {
                        "agent_id": "expense_approval_workflow",
                        "agent_type": "root",
                    }
                },
                "turns": [
                    {
                        "turn_index": 0,
                        "turn_id": "turn_0",
                        "events": events,
                    }
                ],
            },
        }

        if final_response:
            eval_case_dict["responses"] = [{"response": final_response}]

        eval_cases.append(EvalCase.model_validate(eval_case_dict))

    result_dataset = EvaluationDataset(eval_cases=eval_cases)
    output_path = Path("artifacts/traces/generated_traces.json")
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with open(output_path, "w", encoding="utf-8") as f:
        f.write(result_dataset.model_dump_json(indent=2, exclude_none=True))

    print(
        f"Successfully generated traces for {len(eval_cases)} cases. "
        f"Saved to: {output_path}"
    )


if __name__ == "__main__":
    asyncio.run(main())
