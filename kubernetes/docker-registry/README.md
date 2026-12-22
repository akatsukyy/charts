# Docker Registry Chart

Deploy a Docker Registry with one of two storage backends:

- `s3`: SeaweedFS S3 backend
- `filesystem`: PVC/hostPath PV backend


## Install

Run commands from the parent chart directory, for example `charts/kubernetes`.

### SeaweedFS S3

```bash
helm -n registry upgrade --install registry ./docker-registry/ \
  --create-namespace \
  --set registry.storageBackend=s3 \
  --set imagePullSecret.username=<username> \
  --set imagePullSecret.password=<token> \
  --set registry.http.secret=<stable-random-secret> \
  --set registry.s3.accesskey=<s3-access-key> \
  --set registry.s3.secretkey=<s3-secret-key>
```

### Filesystem HostPath PV

```bash
helm -n registry upgrade --install registry ./docker-registry/ \
  --create-namespace \
  --set registry.storageBackend=filesystem \
  --set imagePullSecret.username=<username> \
  --set imagePullSecret.password=<token> \
  --set registry.http.secret=<stable-random-secret>
```

## Backend Selection

Set the backend with:

```yaml
registry:
  storageBackend: s3 # s3 | filesystem
  http:
    secret: "<stable-random-secret>"
```

The examples above use legacy inline parameters. Prefer existing Secrets
or automatic initialization to keep credentials out of render output.
Use `registry.http.existingSecret` (key `httpSecret`) or omit both HTTP
settings to generate a signing key once. For external S3 use
`registry.s3.existingSecret` (keys `accesskey`, `secretkey`) with a
pre-created bucket. External mode skips the legacy bucket Job.

### Managed S3 with Argo CD

Build the runtime from this directory with
`docker build -f Dockerfile.provision -t "$IMAGE" .` and supply a tested
digest accessible to the cluster. The chart embeds provision.py in the Job.
Use an existing image pull Secret for a private runtime.

```yaml
registry:
  storageBackend: s3
  http:
    existingSecret: existing-signing-key
  s3:
    managed: true
    bucket: registry
    identity: private-registry
    adminSecret: bucket-bootstrap
    isolationBucket: "" # Set to an unrelated existing bucket for a denial check
imagePullSecret:
  existingSecret: runtime-pull-secret
provision:
  image: "<approved-runtime@sha256:digest>"
```

Keep the current bucket, endpoint and root directory. Preserve the referenced
Secrets independently before retiring inline parameters. The admin Secret
must have accesskey and secretkey. Only the Job consumes it in managed mode.
SeaweedFS 4.39 filer IAM uses GetUser/CreateUser on port 18888. This client
requires a trusted isolated network with plaintext gRPC and no required JWT.
Verify access controls before enabling it. Never expose filer IAM publicly.

Wave -2 creates RBAC and metadata-only Secrets. The wave -1 Sync hook
initializes empty Secrets with resourceVersion preconditions. The default
wave changes the Deployment Secret references. Do not force-replace Secrets.
Verify Argo CD preserves Job-owned data and reports no drift. Failed hooks
are retained until the next sync. Native Helm upgrades with a retained
Job can encounter immutable fields. Use Argo CD for this lifecycle.

If IAM and Secret state diverge, stop and reconcile from a verified backup.
Creation across the two APIs is non-atomic. Never overwrite a conflicting
identity. Confirm bucket isolation, old image digests, push/pull and a second
sync before retiring obsolete parameters. With prune disabled, explicitly
review the orphaned legacy Job and Secrets. Retain the Job's admin reference.
For rollback before cleanup, revert the migration via Git and restore the
previous parameter references. After cleanup restore verified Secret backups
first. Preserve buckets, objects and the HTTP key throughout.

Run `python3 test_render.py` here with Helm and PyYAML. Run test_provision.py
from an isolated directory containing the 4.39 weed binary and generated
iam_pb2 modules on PYTHONPATH with the runtime dependencies. It starts a
loopback server and leaves a private temporary fixture directory for review.

`storage.cache.blobdescriptor` is intentionally not rendered because it can hide
filesystem consistency issues during bootstrap/migrate writes.

## S3 Backend

Use this mode when the registry stores blobs through the SeaweedFS S3 API.

```yaml
registry:
  storageBackend: s3
  http:
    secret: "<stable-random-secret>"
  s3:
    bucket: registry
    region: us-east-1
    secure: false
    rootdirectory: /
    endpointOverride: ""
    accesskey: ""
    secretkey: ""
    v4auth: true
    forcepathstyle: true
    chunksize: 5242880
    multipartcopythresholdsize: 5368709120
    multipartcopychunksize: 33554432
    multipartcopymaxconcurrency: 1

seaweedfs:
  serviceName: seaweedfs-s3
  namespace: seaweedfs
  port: 8333
  protocol: http
  filerServiceName: seaweedfs-filer-client
  filerPort: 8888
```

Legacy inline S3 mode renders the bucket creation Job.

## Filesystem Backend

Use this mode when the registry stores blobs on a mounted PVC/hostPath PV.

```yaml
registry:
  storageBackend: filesystem
  http:
    secret: "<stable-random-secret>"
  replicaCount: 3
  strategy:
    type: Recreate
  filesystem:
    rootdirectory: /var/lib/registry
    delete:
      enabled: true
  sharedVolume:
    enabled: true
    volumeName: "docker-registry"
    path: "/opt/shared/registry"
    mountPath: /var/lib/registry
    pvcName: "docker-registry-pvc"
    storageSize: 20Gi
    accessModes: ReadWriteOnce
    storageClass: registry-local
    reclaimPolicy: Retain
```

In `filesystem` mode, the chart renders PV/PVC templates and does not render the bucket creation Job.

`registry.sharedVolume` uses a hostPath PV with `ReadWriteOnce` by default. The Deployment does not render node scheduling constraints, so the chart does not pin registry pods to a specific node. Multiple registry pods reference the same PVC; with `ReadWriteOnce`, Kubernetes storage semantics still allow read-write mounting only on one node at a time.
