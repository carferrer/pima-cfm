#!/bin/sh
set -eu
# Pass only the configuration path. Secrets never become process arguments.
exec python -u /app/pima_server.py --options-file "${OPTIONS_FILE:-/data/options.json}"
