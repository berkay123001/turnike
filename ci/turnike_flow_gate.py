"""Entry point the Duo flow runs from the TRUSTED copy of the gate (default branch).

agent-config.yml extracts gate/ from the default branch into /tmp/turnike-trusted,
so the code that gates an MR is never the MR's own (possibly modified) copy:

    /tmp/turnike-trusted/venv/bin/python -I /tmp/turnike-trusted/ci/turnike_flow_gate.py entry
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gate.flow_gate import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
