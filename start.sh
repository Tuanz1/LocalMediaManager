#!/usr/bin/env bash
set -e
cd "$(dirname "$0")/backend"
python3 -m uvicorn app:app --host 0.0.0.0 --port 8000 --timeout-keep-alive 75
