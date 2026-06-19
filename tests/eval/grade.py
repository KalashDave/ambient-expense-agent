import sys
import os
from unittest.mock import MagicMock
import dotenv

# Load environment variables from .env
dotenv.load_dotenv()

# Clean up any leftover lock file from previous evaluations
if os.path.exists("eval_lock.lock"):
    try:
        os.remove("eval_lock.lock")
    except Exception:
        pass

import google.auth

# Mock google.auth.default to prevent DefaultCredentialsError when using vertexai.Client
mock_credentials = MagicMock()
mock_credentials.universe_domain = "googleapis.com"
google.auth.default = MagicMock(return_value=(mock_credentials, "dummy-project"))

# Configure CLI arguments for the evaluation grade command
sys.argv = [
    "agents-cli",
    "eval",
    "grade",
    "--traces",
    "artifacts/traces/generated_traces.json",
    "--output",
    "artifacts/eval_results/",
    "--config",
    "tests/eval/eval_config.yaml",
]

# Import and execute main command from the locally installed google-agents-cli
from google.agents.cli.main import main
from google.agents.cli.eval.cmd_grade import cmd_grade

original_callback = cmd_grade.callback
def wrapped_callback(*args, **kwargs):
    try:
        return original_callback(*args, **kwargs)
    except Exception as e:
        import traceback
        print("--- ROOT CAUSE EXCEPTION TRACEBACK ---", file=sys.stderr)
        traceback.print_exc()
        print("--------------------------------------", file=sys.stderr)
        raise e
cmd_grade.callback = wrapped_callback

if __name__ == "__main__":
    main()
