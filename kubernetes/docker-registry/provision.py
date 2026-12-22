import base64
import json
import os
from pathlib import Path
import re
import secrets
import ssl
import sys
import time
from urllib.request import Request, urlopen

env = os.environ


class Secrets:
    def __init__(self):
        root = Path("/var/run/secrets/kubernetes.io/serviceaccount")
        self.context = ssl.create_default_context(cafile=str(root / "ca.crt"))
        self.headers = {"Authorization": "Bearer " + (root / "token").read_text(),
                        "Content-Type": "application/json"}
        ns = (root / "namespace").read_text().strip()
        self.url = f"https://kubernetes.default.svc/api/v1/namespaces/{ns}/secrets"

        self.versions = {}

    def get(self, name):
        with urlopen(Request(self.url + "/" + name, headers=self.headers),
                     context=self.context, timeout=10) as response:
            obj = json.load(response)
        if obj["type"] != "Opaque":
            raise ValueError("invalid Secret type")
        if not obj.get("data"):
            self.versions[name] = obj["metadata"]["resourceVersion"]
            return None
        return {k: base64.b64decode(v, validate=True).decode()
                for k, v in obj["data"].items()}

    def create(self, name, values):
        body = {"metadata": {"resourceVersion": self.versions.pop(name)},
                "data": {k: base64.b64encode(v.encode()).decode() for k, v in values.items()}}
        headers = dict(self.headers, **{"Content-Type": "application/merge-patch+json"})
        request = Request(self.url + "/" + name, json.dumps(body).encode(), headers, method="PATCH")
        with urlopen(request, context=self.context, timeout=10) as response:
            if response.status != 200:
                raise RuntimeError()


def ensure_http(store, name):
    current = store.get(name)
    if current is None:
        store.create(name, {"httpSecret": secrets.token_hex(32)})
    elif not current.get("httpSecret"):
        raise ValueError("invalid signing secret")


def client(keys):
    import boto3
    from botocore.config import Config
    return boto3.client("s3", endpoint_url=env["ENDPOINT"], region_name=env["REGION"],
                        aws_access_key_id=keys["accesskey"], aws_secret_access_key=keys["secretkey"],
                        config=Config(signature_version="s3v4", s3={"addressing_style": "path"},
                                      connect_timeout=4, read_timeout=8, retries={"max_attempts": 1}))


def iam_channel(root=Path("/var/run/registry-iam")):
    import grpc

    credentials = grpc.ssl_channel_credentials(
        root_certificates=(root / "ca.crt").read_bytes(),
        private_key=(root / "tls.key").read_bytes(),
        certificate_chain=(root / "tls.crt").read_bytes(),
    )
    token = root / "token"
    if token.exists():
        bearer = token.read_text().strip()
        if not bearer:
            raise ValueError("empty IAM token")
        credentials = grpc.composite_channel_credentials(
            credentials, grpc.access_token_call_credentials(bearer))
    return grpc.secure_channel(env["FILER"], credentials)


def ensure_s3(store):
    import grpc
    import iam_pb2 as pb
    from iam_pb2_grpc import SeaweedIdentityAccessManagementStub
    from botocore.exceptions import ClientError

    bucket, user, name = env["BUCKET"], env["IDENTITY"], env["TARGET"]
    if not re.fullmatch("[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket):
        raise ValueError("invalid bucket")
    actions = [f"{op}:{bucket}" for op in ("Read", "Write", "List")]
    keys = store.get(name)
    with iam_channel() as channel:
        iam = SeaweedIdentityAccessManagementStub(channel)
        request = pb.GetUserRequest(username=user)
        try:
            identity = iam.GetUser(request, timeout=10).identity
        except grpc.RpcError as exc:
            if exc.code() != grpc.StatusCode.NOT_FOUND:
                raise
            identity = None
        if (keys is None) != (identity is None):
            raise ValueError("partial provisioning")
        if keys is None:
            keys = {"accesskey": secrets.token_hex(10), "secretkey": secrets.token_hex(32)}
        if not keys.get("accesskey") or not keys.get("secretkey"):
            raise ValueError("invalid credentials")
        credential = pb.Credential(access_key=keys["accesskey"], secret_key=keys["secretkey"])
        if identity is None:
            desired = pb.Identity(name=user, actions=actions, credentials=[credential])
            iam.CreateUser(pb.CreateUserRequest(identity=desired), timeout=10)
            store.create(name, keys)
            identity = iam.GetUser(request, timeout=10).identity
        if (identity.name != user or identity.disabled or identity.is_static or
                identity.policy_names or identity.service_account_ids or
                sorted(identity.actions) != sorted(actions) or len(identity.credentials) != 1 or
                identity.credentials[0].status not in ("", "Active") or
                identity.credentials[0].access_key != credential.access_key or
                identity.credentials[0].secret_key != credential.secret_key):
            raise ValueError("unexpected IAM state")

    admin = client({"accesskey": env["ADMIN_ACCESS"], "secretkey": env["ADMIN_SECRET"]})
    try:
        admin.head_bucket(Bucket=bucket)
    except ClientError as exc:
        if exc.response["ResponseMetadata"]["HTTPStatusCode"] != 404:
            raise
        admin.create_bucket(Bucket=bucket)
    registry = client(keys)
    for attempt in range(15):
        try:
            registry.list_objects_v2(Bucket=bucket, MaxKeys=1)
            break
        except ClientError:
            if attempt == 14:
                raise
            time.sleep(2)
    other = env.get("OTHER")
    if other:
        admin.head_bucket(Bucket=other)
        try:
            registry.list_objects_v2(Bucket=other, MaxKeys=1)
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "AccessDenied":
                raise
        else:
            raise ValueError("unexpected bucket access")


if __name__ == "__main__":
    try:
        store = Secrets()
        if env.get("HTTP_NAME"):
            ensure_http(store, env["HTTP_NAME"])
        if env.get("TARGET"):
            ensure_s3(store)
        print("Provisioning verified")
    except Exception as exc:
        sys.exit("Provisioning failed: " + type(exc).__name__)
