# /// script
# requires-python = ">=3.11"
# dependencies = ["playwright>=1.40", "lxml>=5", "pyyaml>=6"]
# ///
"""Entry point for the sofifa scraper (PLAN T5.1).

The implementation lives in ``app/scripts/sofifa_scrape.py`` so it can be
imported and unit-tested as ``app.scripts.sofifa_scrape``. This shim exists so
the documented Mac invocation works without installing the backend:

    uv run backend/scripts/sofifa_scrape.py --discover
    uv run backend/scripts/sofifa_scrape.py --from-cache

`uv` installs playwright/lxml/pyyaml from the PEP 723 metadata above; nothing is
added to the backend's own dependencies (no browser in any container, PLAN E1).
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.scripts.sofifa_scrape import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
