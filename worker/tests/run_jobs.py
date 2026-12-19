"""Test-only: run every queued job with the stub coach model (tests/stub_writer.py),
then exit. The e2e replay (web/e2e/cycle.spec.ts) calls it after each upload, since
no API key exists and the real API must never be called from tests.

    DATABASE_URL=... ENCRYPTION_MASTER_KEY=... uv run python tests/run_jobs.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]  # fakes and stub_writer; jobs

from stub_writer import StubWriter

import jobs


def main() -> None:
    ran = []
    while (jid := jobs.run_one(client=StubWriter())) is not None:
        ran.append(jid)
    print(json.dumps({"ran": ran}))


if __name__ == "__main__":
    main()
