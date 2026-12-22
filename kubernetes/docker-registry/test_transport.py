"""Check the Job's TLS and token handling against an isolated gRPC fixture."""
from concurrent.futures import ThreadPoolExecutor
import os
import secrets
import subprocess
from unittest.mock import patch

import grpc

from provision import iam_channel


def verify_transport(root):
    cert, key = root / "tls.crt", root / "tls.key"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                    "-keyout", str(key), "-out", str(cert), "-days", "1",
                    "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1"],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    (root / "ca.crt").write_bytes(cert.read_bytes())
    token = secrets.token_hex(32)
    (root / "token").write_text(token)

    def check(request, context):
        if dict(context.invocation_metadata()).get("authorization") != "Bearer " + token:
            context.abort(grpc.StatusCode.UNAUTHENTICATED, "missing authorization")
        return b"ok"

    tls = grpc.ssl_server_credentials([(key.read_bytes(), cert.read_bytes())],
                                      root_certificates=cert.read_bytes(), require_client_auth=True)
    with ThreadPoolExecutor(max_workers=1) as pool:
        server = grpc.server(pool)
        server.add_generic_rpc_handlers((grpc.method_handlers_generic_handler(
            "fixture", {"Check": grpc.unary_unary_rpc_method_handler(check)}),))
        port = server.add_secure_port("127.0.0.1:0", tls)
        server.start()
        try:
            with patch.dict(os.environ, FILER=f"127.0.0.1:{port}"):
                with iam_channel(root) as channel:
                    assert channel.unary_unary("/fixture/Check")(b"", timeout=5) == b"ok"
        finally:
            server.stop(0).wait()
    print("mTLS and bearer transport PASS")
