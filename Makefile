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

.PHONY: install playground start test generate-traces grade

# Syncs dependency packages using uv
install:
	agents-cli install

# Launches the interactive web playground local developer UI
playground:
	agents-cli playground

# Starts the FastAPI event-driven web service
start:
	uv run uvicorn expense_agent.fast_api_app:app --host 0.0.0.0 --port 8000

# Runs the automated pytest test suite
test:
	uv run pytest

# Generates evaluation traces locally
generate-traces:
	uv run --extra eval python tests/eval/generate_traces.py

# Grades the generated traces using LLM-as-a-judge metrics locally
grade:
	uv run --extra eval python tests/eval/grade.py
