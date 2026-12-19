"""Test-only job poller for the web e2e suite (web/e2e/upload-to-report.spec.ts).

Runs the real jobs.run_one loop (claim, dedupe, analyze, write_report, store) with
the writer model replaced by fakes.StubWriterClient, which builds its draft from
the request's llm_view and never touches the network. There is no API key in tests,
and this must never call the real API.

Never deploy this: production runs `uv run python jobs.py`. It lives under tests/
and refuses to start unless E2E_STUB_WRITER=1 (set only by the e2e spec).

    E2E_STUB_WRITER=1 DATABASE_URL=... ENCRYPTION_MASTER_KEY=... uv run python tests/e2e_poller.py

Prints "e2e poller ready" once imported and polling; stops on SIGTERM/SIGINT.
"""

from __future__ import annotations

import logging
import os
import signal
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]  # the worker modules, then fakes

import jobs  # noqa: E402
from fakes import StubWriterClient  # noqa: E402


def main() -> None:
    if os.environ.get("E2E_STUB_WRITER") != "1":
        sys.exit("e2e_poller.py is a test-only poller with a stub writer; set E2E_STUB_WRITER=1 to run it")
    logging.basicConfig(level=logging.INFO)
    interval = float(os.environ.get("JOB_POLL_SECONDS", "0.5"))
    client = StubWriterClient()
    stop = False

    def _stop(*_: object) -> None:
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    jobs.default_envelope()  # fail fast on a missing master key
    print("e2e poller ready", flush=True)
    while not stop:
        if jobs.run_one(client=client) is None:
            time.sleep(interval)


if __name__ == "__main__":
    main()
