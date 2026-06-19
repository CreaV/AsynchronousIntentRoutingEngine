#!/usr/bin/env bash
# Run the test suite.
#
# This dev machine has ROS (jazzy) on the Python path, which ships pytest
# plugins (launch_testing*) that break pytest collection. We disable plugin
# autoload and load only pytest-asyncio explicitly to get a clean run.
set -euo pipefail

PYTHON="${PYTHON:-python}"

PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 exec "${PYTHON}" -m pytest -p pytest_asyncio.plugin "$@"
