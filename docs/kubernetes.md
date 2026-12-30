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
  - https://github.com/kleintech/jandy-home-webui//k8s?ref=v1.2.0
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

To record the temperatures in Prometheus and graph them in Grafana (see the README's
[Temperature history](../README.md#temperature-history-prometheus)), add the
`k8s/prometheus` component to your overlay. It needs the Prometheus Operator's CRDs
(kube-prometheus-stack and similar) and release 1.1.0 or later:

```yaml
# my-pool/kustomization.yaml
resources:
  - https://github.com/kleintech/jandy-home-webui//k8s?ref=v1.2.0
components:
  - https://github.com/kleintech/jandy-home-webui//k8s/prometheus?ref=v1.2.0
```

It adds:

- **A ServiceMonitor**, so Prometheus scrapes `/metrics` every minute. While it does, the app
  keeps polling iAqualink every `IDLE_POLL_SECONDS` (default 300) even with nobody on the
  page. Nothing to configure.
- **The dashboard, as a ConfigMap labelled `grafana_dashboard: "1"`**, which Grafana's
  dashboard sidecar loads (kube-prometheus-stack's default). It asks which Prometheus data
  source and namespace to show.

For the graph in the page itself (release 1.2.0 or later), also tell the app where Prometheus is, in the same overlay
(the address below is kube-prometheus-stack's usual one; `kubectl get svc -A | grep 9090`
shows yours):

```yaml
patches:
  - target: {kind: ConfigMap, name: pool-config}
    patch: |
      - op: add
        path: /data/PROMETHEUS_URL
        value: http://kube-prometheus-stack-prometheus.monitoring:9090
      # Only this copy's readings, if Prometheus scrapes more than one:
      - op: add
        path: /data/PROMETHEUS_SELECTOR
        value: namespace="pool"
```

The pod reads these when it starts: after changing them, run
`kubectl -n <ns> rollout restart deployment pool`.

**kube-prometheus-stack only picks up ServiceMonitors labelled with its Helm release name**
(`release: <name>`, unless `prometheus.prometheusSpec.serviceMonitorSelectorNilUsesHelmValues`
is `false`). The component's ServiceMonitor is labelled `release: kube-prometheus-stack`, the
chart's own name. If you installed the chart under another name (`helm list -A` shows it),
patch the label in the same overlay:

```yaml
patches:
  - target: {kind: ServiceMonitor, name: pool}
    patch: |-
      - op: replace
        path: /metadata/labels/release
        value: <your release name>
```

If the dashboard doesn't appear:

- **kube-prometheus-stack** loads dashboards from every namespace by default
  (`grafana.sidecar.dashboards.searchNamespace: ALL`). If yours doesn't, set that, or import
  `k8s/prometheus/pool-temperatures.json` in Grafana by hand.
- **The standalone Grafana chart** has the dashboard sidecar off. Turn it on with
  `sidecar.dashboards.enabled: true`, `label: grafana_dashboard`, `labelValue: "1"` and
  `searchNamespace: ALL`, or import the JSON by hand.

**Without the Prometheus Operator**, leave the component out: the pod already carries the
`prometheus.io/scrape` annotations that the prometheus-community chart scrapes by default.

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
