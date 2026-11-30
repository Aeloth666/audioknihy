"""Entry point: python -m pomocnik (serves the web UI on 0.0.0.0:8765)."""
from __future__ import annotations

import logging
import os

import uvicorn

from pomocnik.web import create_app


def main() -> None:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    app = create_app(os.environ.get("CONFIG_DIR", "/config"))
    port = int(os.environ.get("PORT", "8765"))
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="info")


if __name__ == "__main__":
    main()