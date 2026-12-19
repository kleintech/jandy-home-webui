# Deploying on Kubernetes

[Back to the README](../README.md)

`k8s/` is a kustomization (Deployment, Service, Ingress, ConfigMap, and a
PersistentVolumeClaim `pvc.yaml` for saved Settings) written for the author's home lab, which uses Traefik ingress, wildcard TLS from a default TLSStore, an in-cluster registry and Argo CD. Copy it and change these for your cluster:

| File | Change |
|---|---|
| `k8s/kustomization.yaml` | under `images:`, keep `name:` (it's what gets replaced), add `newName: <registry>/jandy-home-webui` and set `newTag` |
| `k8s/ingress.yaml` | `ingressClassName`, hosts, and TLS (`secretName` if you don't have a default certificate) |
| `k8s/short-name.yaml` | the short LAN name (`http://pool/` redirects to the HTTPS host) and its target; Traefik-only, so remove it from `kustomization.yaml` otherwise |
| `k8s/configmap.yaml` | delete the `SPA_*`, `POOL_*` and `JANDY_*_DEVICE` keys: they're for the older image the author still runs, and do nothing in this version (never the owner PIN or secret: this file is in git) |
| `k8s/pvc.yaml` | `storageClassName`, if you don't want the cluster's default StorageClass |

Then build, push and apply:

```bash
docker build -t <registry>/jandy-home-webui:<tag> .
docker push <registry>/jandy-home-webui:<tag>

kubectl create namespace pool
kubectl -n pool create secret generic iaqualink-credentials \
  --from-literal=IAQUALINK_USERNAME='you@example.com' \
  --from-literal=IAQUALINK_PASSWORD='…' \
  --from-literal=OWNER_PIN='<6-12 digits>' \
  --from-literal=OWNER_SECRET="$(openssl rand -hex 32)"
kubectl -n pool apply -k k8s/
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
- **`deploy/dev/` is an overlay that always runs the mock backend.** Change its host, and set
  `name:` under `images:` to your `newName` (otherwise the tag below is never filled in). It never loads the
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
