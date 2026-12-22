import json
import os
import secrets
import subprocess
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

import grpc

from provision import client, ensure_http, ensure_s3
from botocore.exceptions import ClientError
from test_registry import exercise
from test_transport import verify_transport


class Store(dict):
    def create(self, name, values):
        assert name not in self
        self[name] = values


def keys():
    return dict(accesskey=secrets.token_hex(10), secretkey=secrets.token_hex(32))


def rejected(store):
    try:
        ensure_s3(store)
    except ValueError:
        return
    raise AssertionError("inconsistency accepted")


@patch("provision.iam_channel", new=lambda: grpc.insecure_channel("127.0.0.1:28888"))
def run():
    store = Store()
    ensure_http(store, "http")
    signing = store["http"]["httpSecret"]
    ensure_http(store, "http")
    assert signing and store["http"]["httpSecret"] == signing
    print("HTTP persistence PASS")
    a, r = keys(), keys()
    os.environ.update(ADMIN_ACCESS=a["accesskey"], ADMIN_SECRET=a["secretkey"],
                      ENDPOINT="http://127.0.0.1:18333", FILER="127.0.0.1:28888",
                      REGION="us-east-1", IDENTITY="private-registry", TARGET="managed",
                      BUCKET="registry", OTHER="unrelated")
    path = Path(tempfile.mkdtemp(dir=".")).resolve()
    verify_transport(path)
    exercise(path, signing)
    config = path / "static.json"
    config.write_text(json.dumps({"identities": [
        dict(name=name, actions=actions, credentials=[dict(accessKey=k["accesskey"], secretKey=k["secretkey"])])
        for name, actions, k in [("admin", ["Admin", "Read", "Write"], a), ("reader", ["Read"], r)]
    ]}))
    weed = str(Path("weed").resolve())
    proc = subprocess.Popen([weed, "-logtostderr=true", "server", "-ip=127.0.0.1",
                             "-ip.bind=127.0.0.1", "-master.port=19333", "-volume.port=18080",
                             "-filer.port=18888", "-s3", "-s3.port=18333", "-s3.config=" + str(config),
                             "-dir=" + str(path), "-volume.max=8"], cwd=path,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            env={"TMPDIR": str(path), "HOME": str(path)})
    try:
        time.sleep(9)
        assert proc.poll() is None
        admin = client(a)
        admin.create_bucket(Bucket="unrelated")
        admin.put_object(Bucket="unrelated", Key="original", Body=b"original")
        rejected({"managed": keys()})
        ensure_s3(store)
        print("provision, list and isolation PASS")
        registry = client(store["managed"])
        for operation in [registry.get_object, registry.put_object]:
            try:
                operation(Bucket="unrelated", Key="original")
            except ClientError as exc:
                assert exc.response["Error"]["Code"] == "AccessDenied"
            else:
                raise AssertionError("unrelated object accessible")
        print("unrelated GET/PUT denied PASS")
        registry.put_object(Bucket="registry", Key="test", Body=b"data")
        saved = store["managed"].copy()
        ensure_s3(store)
        assert saved == store["managed"]
        assert registry.get_object(Bucket="registry", Key="test")["Body"].read() == b"data"
        assert client(r).get_object(Bucket="unrelated", Key="original")["Body"].read() == b"original"
        rejected({})
        rejected({"managed": keys()})
        print("read/write, persistence, static users and drift PASS")
        exercise(path, signing, saved)
    finally:
        proc.terminate()
        proc.wait(timeout=90)


if __name__ == "__main__":
    try:
        run()
    except Exception as exc:
        import traceback
        for frame in traceback.extract_tb(exc.__traceback__):
            print(Path(frame.filename).name, frame.lineno)
        raise SystemExit("FAIL " + type(exc).__name__ + " " + str(getattr(exc, "code", ""))) from None
