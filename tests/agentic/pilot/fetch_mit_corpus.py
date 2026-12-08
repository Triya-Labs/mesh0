#!/usr/bin/env python3
"""The 8 models of the first pilot (PRE_BETA_PLAN.md section 2) into pilot-models/mit-corpus/, as before:

    python3 -I tests/agentic/pilot/fetch_mit_corpus.py             # licences + downloads + SOURCES.md
    python3 -I tests/agentic/pilot/fetch_mit_corpus.py --dry-run   # licence checks only, nothing downloaded
    python3 -I tests/agentic/pilot/fetch_mit_corpus.py --only gt2_pulley_20t,foxtrot_cube_hole

Since Wave C (PR-C5) the pilot suite has 62 models and one fetch script, `fetch_pilot_corpus.py`; this command is
`fetch_pilot_corpus.py --suite first8` and keeps the ids, the folder and the checks of the first pilot.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # `python3 -I` leaves the script's folder off the path

import fetch_pilot_corpus  # noqa: E402

if __name__ == "__main__":
    sys.exit(fetch_pilot_corpus.main(default_suite="first8"))
