import subprocess
import json
from unittest.mock import patch

from provision import Secrets, ensure_http
import yaml


def render(settings):
    command = ["helm", "template", "private-registry", ".", "-n", "registry",
               "--set", "imagePullSecret.enabled=false," + settings]
    raw = subprocess.check_output(command)
    assert raw == subprocess.check_output(command)
    return {o["kind"]: o for o in yaml.safe_load_all(raw) if o}


def refs(items):
    pod = items["Deployment"]["spec"]["template"]["spec"]
    return [e["valueFrom"]["secretKeyRef"]["name"] for e in pod["containers"][0]["env"]
            if "valueFrom" in e]


managed = "registry.s3.managed=true,registry.s3.adminSecret=admin,registry.s3.iamClientSecret=iam,provision.image=test"
items = render(managed)
names = refs(items)
assert names[0].endswith("-http")
assert names[1] == names[2] and names[1].endswith("-managed-s3")
assert "admin" not in names
assert items["Role"]["rules"][0]["resourceNames"] == names[:2]
job = items["Job"]
assert job["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"] == "-1"
script = job["spec"]["template"]["spec"]["containers"][0]["args"][0]
compile(script, "provision.py", "exec")
assert "ensure_s3(store)" in script
assert "insecure_channel" not in script
assert job["spec"]["template"]["spec"]["volumes"][0]["secret"]["secretName"] == "iam"
assert items["Role"]["rules"][0]["verbs"] == ["get", "patch"]
pod = items["Deployment"]["spec"]["template"]["spec"]
assert pod["automountServiceAccountToken"] is False
assert not any("secret" in volume for volume in pod["volumes"])
for invalid in ["registry.s3.iamClientSecret=", "registry.s3.existingSecret=other",
                "registry.s3.adminSecret=iam", "registry.s3.bucket=*", "registry.s3.accesskey=dummy"]:
    result = subprocess.run(["helm", "template", "test", ".", "--set", managed + "," + invalid],
                            capture_output=True)
    assert result.returncode != 0 and b"execution error" in result.stderr
print("managed PASS")
external = render("registry.http.existingSecret=sign,registry.s3.existingSecret=storage")
assert "Job" not in external and "Secret" not in external
assert refs(external) == ["sign", "storage", "storage"]
auto = render("registry.s3.existingSecret=storage")
assert refs(auto)[1:] == ["storage", "storage"]
assert auto["Role"]["rules"][0]["resourceNames"] == refs(auto)[:1]
assert "data" not in auto["Secret"] and "stringData" not in auto["Secret"]
hook = auto["Job"]["spec"]["template"]["spec"]
assert "volumes" not in hook and [e["name"] for e in hook["containers"][0]["env"]] == ["HTTP_NAME"]
assert "iam" not in refs(auto)
print("external PASS")
legacy = render("registry.http.secret=dummy,registry.s3.accesskey=dummy,registry.s3.secretkey=dummy")
assert refs(legacy)[1].endswith("-s3") and "Role" not in legacy
assert legacy["Job"]["metadata"]["name"].endswith("-create-bucket")
assert legacy["Job"]["spec"]["template"]["metadata"]["labels"]["helm.sh/chart"] == "docker-registry-1.3.0"
print("legacy PASS")
fs = render("registry.storageBackend=filesystem")
assert len(refs(fs)) == 1 and "PersistentVolumeClaim" in fs
assert len(fs["Role"]["rules"][0]["resourceNames"]) == 1
print("filesystem and determinism PASS")

# Model the metadata-only Secret created by the first sync wave.
store = Secrets.__new__(Secrets)
store.url = "https://kubernetes.default.svc/api/v1/namespaces/registry/secrets"
store.headers, store.versions, store.context = {}, {}, None
with patch("provision.urlopen") as send:
    response = send.return_value.__enter__.return_value
    response.status = 200
    obj = {"metadata": {"resourceVersion": "7"}, "type": "Opaque"}
    response.read.return_value = json.dumps(obj)
    ensure_http(store, "sign")
    request = send.call_args.args[0]
    assert request.method == "PATCH" and request.full_url.endswith("/secrets/sign")
    body = json.loads(request.data)
    assert body["metadata"]["resourceVersion"] == "7"
    obj["data"] = body["data"]
    response.read.return_value = json.dumps(obj)
    ensure_http(store, "sign")
    assert send.call_count == 3 and send.call_args.args[0].get_method() == "GET"
print("Secret initialization and reuse PASS")
