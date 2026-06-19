import json

from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from expense_agent.agent import root_agent

session_service = InMemorySessionService()
session = session_service.create_session_sync(
    user_id="test_user", app_name="expense_agent"
)
runner = Runner(
    agent=root_agent, session_service=session_service, app_name="expense_agent"
)

payload = {
    "amount": 150.0,
    "submitter": "alice@company.com",
    "category": "software",
    "description": "IDE License",
    "date": "2026-06-06",
}

message = types.Content(
    role="user", parts=[types.Part.from_text(text=json.dumps(payload))]
)

print("Submitting payload...")
events = list(
    runner.run(
        new_message=message,
        user_id="test_user",
        session_id=session.id,
    )
)

print("\n--- Workflow Events ---")
for event in events:
    if event.content and event.content.parts:
        for part in event.content.parts:
            if part.text:
                print(f"Message: {part.text}")
    if event.output is not None:
        print(f"Output: {event.output}")
    if event.interrupted:
        print("Workflow Interrupted! Waiting for human input.")
