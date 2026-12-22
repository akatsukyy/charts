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

### External S3 without IAM provisioning

```yaml
imagePullSecret:
  existingSecret: registry-images
registry:
  storageBackend: s3
  s3:
    existingSecret: registry-storage
    bucket: registry
    endpointOverride: https://s3.example.org
    secure: true
    region: us-east-1
```

Grant the storage identity access only to its bucket. No filer IAM client,
admin Secret or custom runtime is needed. For new releases the signing Job
uses Python's standard library. For migration, set registry.http.existingSecret
to the original signing Secret and keep it externally managed before removing
old inline values. Keep the same endpoint, bucket and root directory. Rotate
external credentials by updating the reference or rolling the pods after
the external Secret changes. Environment variables are read at pod startup.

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
    iamClientSecret: filer-client
    isolationBucket: "" # Set to an unrelated existing bucket for a denial check
imagePullSecret:
  existingSecret: runtime-pull-secret
provision:
  image: "<approved-runtime@sha256:digest>"
```

Keep the current bucket, endpoint and root directory. Preserve the referenced
Secrets independently before retiring inline parameters. The admin Secret
must have accesskey and secretkey. Only the Job consumes it in managed mode.
SeaweedFS 4.39 filer IAM uses GetUser/CreateUser on port 18888. Managed mode
requires a separate Secret with ca.crt, tls.crt and tls.key for mutual TLS.
Include a token key with a pre-issued bearer token when required by the filer.
Use a certificate valid for the filer service DNS name. Verify the server
requires authorization, configure token renewal outside the chart and test
against the target IAM setup before migration. There is no plaintext fallback.
Remove inline S3 keys from the target values and use distinct Secret names.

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

Run `python3 -B test_render.py` here with Helm and PyYAML. The fork workflow
`registry-feature.yml` lists the exact integration prerequisites and checksums.
The test uses loopback SeaweedFS 4.39 and Distribution 3.0.0, pushes an OCI
image, restarts the Registry and verifies the manifest and blobs on both
backends. Test credentials live only in a private temporary fixture directory
and process memory. The local IAM fixture uses a test-only loopback channel.
A separate TLS fixture verifies client certificate and bearer transport.
Kubernetes Secret patching is mocked. Validate actual Argo CD reconciliation
and RBAC separately. After successful tests the fork workflow publishes the
runtime to ghcr.io/akatsukyy/registry-provision tagged with the commit SHA.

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
Its immutable Pod template retains the 1.3.0 chart label to allow upgrading
an existing completed Job. The Job object's own metadata tracks the current
chart version. Avoid changing legacy Job inputs during this upgrade.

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
