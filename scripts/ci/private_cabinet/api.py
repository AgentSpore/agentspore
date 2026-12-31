"""Run real handlers and Redis lifespan without external integrations or scheduled jobs."""

import sys
from unittest.mock import patch

import uvicorn


def local_only(event: str, args: tuple[object, ...]) -> None:
    if (
        event == "socket.connect"
        and isinstance(args[1], tuple)
        and args[1][0] != "127.0.0.1"
    ):
        raise PermissionError("Cabinet tests use loopback only")


def main() -> None:
    sys.addaudithook(local_only)
    from app import main as application

    # Suppress scheduled external side effects only. Requests still use the real lifespan.
    with patch.object(application, "spawn_background_tasks", return_value=[]):
        uvicorn.run(application.app, host="127.0.0.1", port=34971, access_log=False)


if __name__ == "__main__":
    main()
