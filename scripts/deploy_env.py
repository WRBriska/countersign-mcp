"""Write the settings files for both deployed services to .deploy/, which git ignores.

Usage: python scripts/deploy_env.py https://SERVER_URL https://SIGN_IN_URL
Values are written to files and never printed.
"""

import json
import secrets
import sys
from pathlib import Path

from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat

from countersign.config import clean_origin
from demo_idp.provider import SigningKey


def main() -> None:
    server, idp = (clean_origin(url, "URL") for url in sys.argv[1:3])
    folder = Path(__file__).parent.parent / ".deploy"
    folder.mkdir(exist_ok=True)
    key_file, secret_file = folder / "signing-key.pem", folder / "secret.txt"
    if not key_file.exists():
        pem = SigningKey().private.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
        key_file.write_bytes(pem)
    if not secret_file.exists():
        secret_file.write_text(secrets.token_hex(32))
    urls = {"COUNTERSIGN_BASE_URL": server, "COUNTERSIGN_ISSUER": idp}
    jwks = json.dumps(SigningKey(key_file.read_text()).jwks)
    # JSON is valid YAML, which is what gcloud expects.
    (folder / "server.yaml").write_text(json.dumps(urls | {"COUNTERSIGN_JWKS": jwks}))
    (folder / "idp.yaml").write_text(json.dumps(urls))
    print(f"Wrote 4 files to {folder}. Keep signing-key.pem and secret.txt private.")


if __name__ == "__main__":
    main()
