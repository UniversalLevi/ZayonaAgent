"""Run the backend: python -m zayona"""

import sys

import uvicorn
from pydantic import ValidationError

from .config import get_settings


def main() -> int:
    try:
        settings = get_settings()
    except ValidationError as e:
        print(f"Invalid configuration:\n{e}", file=sys.stderr)
        return 2
    uvicorn.run(
        "zayona.app:create_app",
        factory=True,
        host=settings.host,
        port=settings.port,
        log_level="warning",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
