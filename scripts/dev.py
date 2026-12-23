"""Run the server and the demo sign-in service together for local development."""

import asyncio

import uvicorn

from countersign.app import create_app as create_server
from demo_idp.app import create_app as create_idp


async def main() -> None:
    servers = [
        uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, access_log=False))
        for app, port in ((create_server(), 8000), (create_idp(), 9000))
    ]
    print("Server: http://localhost:8000   Demo sign-in: http://localhost:9000")
    await asyncio.gather(*(server.serve() for server in servers))


if __name__ == "__main__":
    asyncio.run(main())
