"""Time from starting the server process to its first answered request.

This is only the part of a cold start we control. A host adds its own time to schedule and
pull the container, so measure again once deployed.
"""

import json
import os
import socket
import statistics
import subprocess
import sys
import time

import httpx2
import jwt

from demo_idp.provider import SigningKey

RUNS = 10
MODERN = "2026-07-28"


def once() -> float:
    with socket.create_server(("127.0.0.1", 0)) as sock:
        port = sock.getsockname()[1]
    base, issuer = f"http://127.0.0.1:{port}", "http://127.0.0.1:9"
    key, now = SigningKey(), int(time.time())
    token = jwt.encode(
        {
            "iss": issuer,
            "aud": f"{base}/mcp",
            "sub": "dana",
            "client_id": "bench",
            "tenant_id": "northwind",
            "role": "analyst",
            "scope": "payops:read",
            "iat": now,
            "exp": now + 300,
        },
        key.private,
        "ES256",
        headers={"kid": key.kid},
    )
    env = os.environ | {
        "COUNTERSIGN_BASE_URL": base,
        "COUNTERSIGN_ISSUER": issuer,
        "COUNTERSIGN_JWKS": json.dumps(key.jwks),
    }
    command = [sys.executable, "-m", "uvicorn", "--factory", "countersign.app:create_app"]
    started = time.perf_counter()
    process = subprocess.Popen([*command, "--port", str(port), "--log-level", "error"], env=env)
    try:
        while time.perf_counter() - started < 30:
            try:
                response = httpx2.post(
                    f"{base}/mcp",
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Accept": "application/json, text/event-stream",
                        "MCP-Protocol-Version": MODERN,
                        "Mcp-Method": "server/discover",
                    },
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "server/discover",
                        "params": {
                            "_meta": {
                                "io.modelcontextprotocol/protocolVersion": MODERN,
                                "io.modelcontextprotocol/clientCapabilities": {},
                            }
                        },
                    },
                )
            except httpx2.TransportError:
                time.sleep(0.02)
                continue
            elapsed = time.perf_counter() - started
            assert MODERN in response.json()["result"]["supportedVersions"], response.text
            return elapsed
        raise TimeoutError("server did not answer within 30 seconds")
    finally:
        process.terminate()
        process.wait()


if __name__ == "__main__":
    once()  # Warm the file cache and compile bytecode, as a built image would have.
    times = sorted(once() for _ in range(RUNS))
    print(f"median {statistics.median(times):.2f} s, slowest {times[-1]:.2f} s, runs {RUNS}")
