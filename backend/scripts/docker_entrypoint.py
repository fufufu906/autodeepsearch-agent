"""Run optional business migrations before starting one Uvicorn worker."""

from __future__ import annotations

import os
import subprocess


def main() -> None:
    """Execute migrations when requested, then replace this process."""
    if os.getenv("RUN_ALEMBIC_MIGRATIONS", "false").lower() == "true":
        subprocess.run(["alembic", "upgrade", "head"], check=True)  # noqa: S603,S607
    os.execvp(  # noqa: S606
        "uvicorn",
        [
            "uvicorn",
            "src1.main:app",
            "--host",
            "0.0.0.0",
            "--port",
            os.getenv("PORT", "8000"),
            "--workers",
            "1",
        ],
    )


if __name__ == "__main__":
    main()
