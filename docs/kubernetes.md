# Deploying on Kubernetes

[Back to the README](../README.md)

`k8s/` is a kustomization (Deployment, Service, Ingress, ConfigMap, and a
PersistentVolumeClaim `pvc.yaml` for saved Settings) that runs the published image,
`ghcr.io/kleintech/jandy-home-webui`. It needs one change, the Ingress host, and maybe a
TLS block. The easiest way is an overlay of your own that leaves this repository's files
alone:

```yaml
# my-pool/kustomization.yaml
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
resources:
  # This repository's k8s/ at a release tag (or a path to your clone's k8s/).
  - https://github.com/kleintech/jandy-home-webui//k8s?ref=v1.0.0
patches:
  - target: {kind: Ingress, name: pool}
    patch: |
      - op: replace
        path: /spec/rules/0/host
        value: pool.your-domain.example
      # Optional: HTTPS with your certificate's Secret (or leave out secretName if your
      # ingress controller has a default certificate).
      - op: add
        path: /spec/tls
        value: [{hosts: [pool.your-domain.example], secretName: pool-tls}]
      # Only if your cluster has no default IngressClass:
      # - op: add
      #   path: /spec/ingressClassName
      #   value: traefik
```

To update, change `ref=` to the new release (see [CHANGELOG.md](../CHANGELOG.md)); its
`k8s/` runs that release's image.

Other things you might change in the overlay:

| What | How |
|---|---|
| Your own build of the image | under `images:`, `name: ghcr.io/kleintech/jandy-home-webui`, with your `newName` and `newTag` |
| Storage class of the settings volume | patch `storageClassName` in the `pool-config-data` PVC (`pvc.yaml`); default: the cluster's default StorageClass |
| Settings such as `POLL_SECONDS` | patch the `pool-config` ConfigMap (`configmap.yaml`). Never put the owner PIN or secret there: this file is in git. Delete any `SPA_*`, `POOL_*` and `JANDY_*_DEVICE` keys left from an unreleased version: they're ignored |

Create the namespace and the Secret, then apply:

```bash
kubectl create namespace pool
kubectl -n pool create secret generic iaqualink-credentials \
  --from-literal=IAQUALINK_USERNAME='you@example.com' \
  --from-literal=IAQUALINK_PASSWORD='…' \
  --from-literal=OWNER_PIN='<6-12 digits>' \
  --from-literal=OWNER_SECRET="$(openssl rand -hex 32)"
kubectl -n pool apply -k my-pool/
```

Then open the page and go through setup. To add or change the owner PIN later, edit the same
Secret (never `configmap.yaml` or anything else in git) and restart the pod: the Secret is loaded
with `envFrom`, and a changed Secret doesn't restart the pod by itself.

```bash
kubectl -n pool patch secret iaqualink-credentials --type merge \
  -p "{\"stringData\":{\"OWNER_PIN\":\"<6-12 digits>\",\"OWNER_SECRET\":\"$(openssl rand -hex 32)\"}}"
kubectl -n pool rollout restart deploy/pool
```

- **Any key in the Secret becomes a setting**, because the Secret is loaded with
  `envFrom`.
- **Don't build the Secret with `--from-env-file` from a file whose values are quoted.**
  kubectl keeps the quotes, and iAqualink then rejects the password.
- **Keep it at one replica.** The Deployment runs one replica with the `Recreate`
  strategy, as a non-root user, with a read-only root filesystem.
- **Saved Settings live on the `pool-config-data` PVC** (64Mi, `ReadWriteOnce`, the
  cluster's default StorageClass). The pod sets `fsGroup: 1000` so uid 1000 can write it,
  but hostPath-based provisioners such as k3s `local-path` don't apply `fsGroup`; it works
  there anyway because `local-path` creates its directories mode 0777. On another
  provisioner, check that the pod can write `/data` (Save says "Settings storage isn't
  available" if not). The PVC is annotated so Argo CD never prunes or deletes it.
- **`deploy/lab/` is the author's own deploy**, as a worked example: their registry and
  image pin, Traefik with a wildcard certificate from its default TLSStore, two hosts, and
  `short-name.yaml`, which redirects the bare LAN name `http://pool/` to the HTTPS host.
- **`deploy/dev/` is an overlay that always runs the mock backend.** It's written for the
  author's lab: change its host, and `newName` under `images:` to your registry. It never loads the
  iAqualink Secret and forces `JANDY_BACKEND=mock`, so you can try changes without touching the pool:
  `kubectl kustomize deploy/dev | sed "s/:dev-image-tag/:<tag>/" | kubectl -n <dev-ns> apply -f -`
  The owner features and the Simulator are read-only there unless you create an optional
  Secret named `pool-dev-owner` in that namespace (don't reuse the real PIN), then restart
  the pod:

  ```bash
  kubectl -n <dev-ns> create secret generic pool-dev-owner \
    --from-literal=OWNER_PIN='<6-12 digits>' \
    --from-literal=OWNER_SECRET="$(openssl rand -hex 32)"
  ```

## Temperature history

This needs a release with `/metrics` (after 1.0.0, see [CHANGELOG.md](../CHANGELOG.md)) in
the overlay's `ref=`. To record the temperatures in Prometheus (see the README's
[Temperature history](../README.md#temperature-history-prometheus)), turn on polling while
nobody has the page open and, with the Prometheus Operator, add a ServiceMonitor to the
overlay:

```yaml
# my-pool/kustomization.yaml: merge these into the overlay's resources: and patches: lists
resources:
  - servicemonitor.yaml
patches:
  - target: {kind: ConfigMap, name: pool-config}
    patch: |
      - op: add
        path: /data/IDLE_POLL_SECONDS
        value: "300"
```

```yaml
# my-pool/servicemonitor.yaml
apiVersion: monitoring.coreos.com/v1
kind: ServiceMonitor
metadata:
  name: pool
spec:
  selector:
    matchLabels:
      app.kubernetes.io/name: pool
  endpoints:
    - port: http
      path: /metrics
      interval: 60s
```

The ConfigMap reaches the pod as environment variables, so on a running deploy restart it
after applying: `kubectl -n pool rollout restart deploy/pool`.

Your Prometheus may only pick up ServiceMonitors with a certain label (the
kube-prometheus-stack chart's default is `release: <its release name>`); add it under
`metadata.labels` if so.

## Pretend pools

`deploy/mocks/` runs four pretend pools side by side, one for each kind in
[`MOCK_POOL`](../README.md#configuration-reference), for trying setup and the page on pools
you don't have. They share one image and one dev namespace, never load the iAqualink Secret,
and forget everything when their pod is replaced. They're built on `deploy/dev`, so make the
changes above there first, then set the host in each `deploy/mocks/*/kustomization.yaml`.

```bash
kubectl -n <dev-ns> create secret generic pool-mocks-owner \
  --from-literal=OWNER_PIN='<6-12 digits>' \
  --from-literal=OWNER_SECRET="$(openssl rand -hex 32)"
kubectl kustomize deploy/mocks | sed "s/:dev-image-tag/:<tag>/" | kubectl -n <dev-ns> apply -f -
# Start one over, as if it had just been installed:
kubectl -n <dev-ns> rollout restart deploy/pool-combo
# Remove them:
kubectl kustomize deploy/mocks | kubectl -n <dev-ns> delete -f -
```
