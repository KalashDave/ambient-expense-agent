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
import gc
import json
import logging
import os
import uuid

from fastapi import FastAPI, HTTPException
from google.adk.cli.api_server import ApiServer
from google.adk.cli.dev_server import DevServer
from google.adk.cli.fast_api import get_fast_api_app
from google.genai import types
from pydantic import BaseModel, Field

from expense_agent.app_utils.telemetry import setup_telemetry
from expense_agent.app_utils.typing import Feedback

# Configure standard Python logging for console logs
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

setup_telemetry()

allow_origins = (
    os.getenv("ALLOW_ORIGINS", "").split(",") if os.getenv("ALLOW_ORIGINS") else None
)

# Artifact bucket for ADK (created by Terraform, passed via env var)
logs_bucket_name = os.environ.get("LOGS_BUCKET_NAME")

AGENT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# In-memory session configuration - no persistent storage
session_service_uri = None

artifact_service_uri = f"gs://{logs_bucket_name}" if logs_bucket_name else None

# Set otel_to_cloud=False explicitly as per checklist
app: FastAPI = get_fast_api_app(
    agents_dir=AGENT_DIR,
    web=True,
    artifact_service_uri=artifact_service_uri,
    allow_origins=allow_origins,
    session_service_uri=session_service_uri,
    otel_to_cloud=False,
)
app.title = "ambient-expense-agent"
app.description = "API for interacting with the Agent ambient-expense-agent"


class PubSubMessage(BaseModel):
    data: str = Field(description="Base64 encoded message payload")
    messageId: str | None = Field(
        None, description="The unique message ID assigned by Pub/Sub"
    )
    publishTime: str | None = Field(None, description="The time of publication")
    attributes: dict[str, str] | None = Field(
        None, description="Additional custom message attributes"
    )


class PubSubPushRequest(BaseModel):
    message: PubSubMessage = Field(description="The message object")
    subscription: str = Field(description="The fully-qualified subscription name")


@app.post("/apps/expense_agent/trigger/pubsub")
async def trigger_pubsub(request: PubSubPushRequest):
    """Processes incoming Pub/Sub trigger messages and feeds them to the workflow."""
    # 1. Normalize the fully-qualified subscription path down to a short name
    subscription_path = request.subscription
    short_sub_name = subscription_path.split("/")[-1]
    user_id = short_sub_name

    logger.info(
        f"Received Pub/Sub message from subscription: {subscription_path} "
        f"(normalized to: {user_id})"
    )

    # 2. Decode the incoming base64 payload
    try:
        decoded_bytes = base64.b64decode(request.message.data)
        decoded_str = decoded_bytes.decode("utf-8")
        try:
            decoded_payload = json.loads(decoded_str)
        except json.JSONDecodeError:
            decoded_payload = decoded_str
    except Exception:
        # Fallback if base64 decoding fails
        try:
            decoded_payload = json.loads(request.message.data)
        except json.JSONDecodeError:
            decoded_payload = request.message.data

    logger.info(f"Decoded message payload: {decoded_payload}")

    # 3. Get the ADK Server instance
    adk_server = getattr(app.state, "adk_server", None)
    if not adk_server:
        for obj in gc.get_objects():
            if isinstance(obj, (ApiServer, DevServer)):
                app.state.adk_server = obj
                adk_server = obj
                break

    if not adk_server:
        logger.error("ADK Server instance not found in memory.")
        raise HTTPException(status_code=500, detail="ADK Server not initialized")

    # 4. Retrieve runner for expense_agent
    try:
        runner = await adk_server.get_runner_async("expense_agent")
    except Exception as e:
        logger.error(f"Failed to get runner for expense_agent: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to get runner: {e}") from e

    # 5. Generate a unique session ID and create the session
    session_id = str(uuid.uuid4())
    try:
        await adk_server.session_service.create_session(
            app_name="expense_agent", user_id=user_id, session_id=session_id
        )
        logger.info(f"Created new workflow session: {session_id} for user: {user_id}")
    except Exception as e:
        logger.error(f"Failed to create session: {e}")
        raise HTTPException(
            status_code=500, detail=f"Failed to create session: {e}"
        ) from e

    # 6. Instantiate new_message and run the workflow asynchronously
    new_message = types.Content(
        role="user",
        parts=[types.Part.from_text(text=json.dumps(decoded_payload))],
    )

    events = []
    try:
        async for event in runner.run_async(
            user_id=user_id,
            session_id=session_id,
            new_message=new_message,
        ):
            logger.info(f"Workflow Event: {event}")
            events.append(event)
    except Exception as e:
        logger.error(f"Error during workflow execution: {e}")
        raise HTTPException(
            status_code=500, detail=f"Error executing workflow: {e}"
        ) from e

    return {
        "status": "success",
        "session_id": session_id,
        "user_id": user_id,
        "events_processed": len(events),
    }


@app.post("/feedback")
def collect_feedback(feedback: Feedback) -> dict[str, str]:
    """Collect and log feedback.

    Args:
        feedback: The feedback data to log

    Returns:
        Success message
    """
    logger.info(f"Feedback received: {feedback.model_dump()}")
    return {"status": "success"}


# Main execution
if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
