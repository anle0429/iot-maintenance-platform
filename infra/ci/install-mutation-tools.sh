#!/bin/sh
# Provision the isolated Jenkins agent as its administrator, from reviewed main.
set -eu

root=$(CDPATH='' cd -- "$(dirname -- "$0")/../.." && pwd)
cd "$root"
git diff --quiet HEAD --
destination=${1:-/opt/iot-mutation}
test ! -e "$destination"
mkdir -p "$destination"
destination=$(CDPATH='' cd -- "$destination" && pwd)
for environment in api observer cosmic; do
  python3.12 -m venv "$destination/$environment"
done

"$destination/api/bin/python" -m pip install \
  -r infra/ci/requirements-serving-tests.lock -r infra/observability/requirements.lock
"$destination/observer/bin/python" -m pip install \
  -r infra/mcp/requirements.txt -r infra/llm-observability/requirements-http.lock \
  -r infra/llm-observability/requirements-tests.lock -r infra/observability/requirements.lock
"$destination/cosmic/bin/python" -m pip install \
  -r infra/mcp/requirements.txt -r infra/mcp/requirements-tests.txt -r infra/mcp/requirements-cosmic-ray.txt
for environment in api observer cosmic; do
  "$destination/$environment/bin/python" -m pip check
done
GOBIN="$destination/api/bin" GOTOOLCHAIN=local go install \
  github.com/avito-tech/go-mutesting/cmd/go-mutesting@v0.0.0-20261002081621-9ce5f731e321
"$destination/api/bin/python" -B scripts/ci-mutation.py tool-inputs > "$destination/inputs.json"
