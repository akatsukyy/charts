"""Exercise real Distribution with the rendered config and disposable data."""
import gzip
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tarfile
import time
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen

import yaml

BASE = "http://127.0.0.1:15000"
REPO = "/v2/acceptance/image/"
MANIFEST = "application/vnd.oci.image.manifest.v1+json"


def request(path, body=None, method="GET", media="application/octet-stream"):
    url = urljoin(BASE, path)
    assert urlsplit(url).netloc == "127.0.0.1:15000"
    headers = {"Content-Type": media, "Accept": MANIFEST}
    with urlopen(Request(url, body, headers, method=method), timeout=12) as response:
        return response.headers, response.read()


def digest(payload):
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def upload(data, media):
    headers, _ = request(REPO + "blobs/uploads/", b"", "POST")
    location = headers["Location"]
    separator = "&" if "?" in location else "?"
    request(location + separator + "digest=" + digest(data), data, "PUT")
    return dict(digest=digest(data), mediaType=media, size=len(data))


def push():
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w") as tar:
        info = tarfile.TarInfo("sample")
        info.size = 4
        tar.addfile(info, io.BytesIO(b"test"))
    raw = archive.getvalue()
    layer = upload(gzip.compress(raw), "application/vnd.oci.image.layer.v1.tar+gzip")
    config = dict(architecture="amd64", os="linux", rootfs=dict(type="layers", diff_ids=[digest(raw)]))
    image = upload(json.dumps(config).encode(), "application/vnd.oci.image.config.v1+json")
    manifest = dict(schemaVersion=2, mediaType=MANIFEST, config=image, layers=[layer])
    data = json.dumps(manifest).encode()
    request(REPO + "manifests/check", data, "PUT", MANIFEST)
    return digest(data)


def pull(expected):
    _, data = request(REPO + "manifests/check")
    assert digest(data) == expected
    manifest = json.loads(data)
    for item in [manifest["config"], *manifest["layers"]]:
        _, payload = request(REPO + "blobs/" + item["digest"])
        assert digest(payload) == item["digest"]


def exercise(path, signing, keys=None):
    backend = "s3" if keys else "filesystem"
    settings = ["imagePullSecret.enabled=false", "registry.storageBackend=" + backend,
                "registry.http.addr=127.0.0.1:15000", "registry.sharedVolume.enabled=false"]
    env = {"REGISTRY_HTTP_SECRET": signing, "OTEL_SDK_DISABLED": "true",
           "OTEL_TRACES_EXPORTER": "none", "HOME": str(path)}
    if keys:
        settings += ["registry.s3.existingSecret=external",
                     "registry.s3.endpointOverride=http://127.0.0.1:18333"]
        env.update(REGISTRY_STORAGE_S3_ACCESSKEY=keys["accesskey"],
                   REGISTRY_STORAGE_S3_SECRETKEY=keys["secretkey"])
    else:
        settings.append("registry.filesystem.rootdirectory=" + str(path / "storage"))
    config = subprocess.check_output(["helm", "template", "test", str(Path(__file__).parent.resolve()),
                                      "-s", "templates/config.yaml", "--set", ",".join(settings)])
    filename = path / (backend + ".yaml")
    filename.write_text(yaml.safe_load(config)["data"]["config.yml"])
    for attempt in range(2):
        proc = subprocess.Popen([str(Path("registry").resolve()), "serve", str(filename)],
                                env=env, cwd=path, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(60):
                if proc.poll() is not None:
                    raise RuntimeError("registry startup failed")
                try:
                    request("/v2/")
                    break
                except OSError:
                    time.sleep(0.25)
            else:
                raise TimeoutError()
            if not attempt:
                expected = push()
            pull(expected)
        finally:
            proc.terminate()
            proc.wait(timeout=30)
    print(backend, "OCI push/pull and restart persistence PASS")
