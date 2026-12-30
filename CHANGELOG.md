# Changelog

What changed in each release. Versions follow [semantic versioning](https://semver.org)
(see CONTRIBUTING.md, "Releasing"); the HTTP API isn't covered and can change in any release.

## [Unreleased]

## [1.2.1] - 2026-12-30

- **Updates show up at once behind Cloudflare and other caching proxies.** The browser could
  keep an old script for hours after an update, so new parts of the page, such as 1.2.0's
  **Temperature history**, didn't appear.

## [1.2.0] - 2026-12-30

- **Temperature history in the page:** set `PROMETHEUS_URL` (the Prometheus that already
  scrapes the app) and a **Temperature history** line appears under the water and air
  temperatures. It opens a graph of the pool, hot tub and air over the last 24 hours or
  7 days. Owners can hide it in Settings → Main page.
- **Security updates in the image:** certifi 2026.11.20 (CVE-2026-144304) and
  opentelemetry-api 1.46.2 (CVE-2026-126360). pip, which the app never used, is no longer
  installed in the image.
- **Dependency updates:** FastAPI 0.168.4 (from 0.142.2) and, for tests, pytest 9.2.0.

## [1.1.0] - 2026-12-25

- **Temperature history:** `GET /metrics` serves the water, air and set point temperatures
  and the main equipment for Prometheus. A reading is left out when it would be wrong: when
  it's old, or when no water is moving past the sensor. While something scrapes it, the app
  keeps polling every `IDLE_POLL_SECONDS` (new, default 300; `0` turns it off), so the
  history has no gaps. The dashboard marks when the heaters and the heat pump (heating or
  chilling) were on.
- **`k8s/prometheus`**, an optional kustomize component: a ServiceMonitor and a Grafana
  dashboard (`pool-temperatures.json`). The pod in `k8s/` now carries `prometheus.io/*`
  scrape annotations.

## [1.0.0] - 2026-12-20

The first release. A phone-sized page for guests to run a Jandy iAqualink pool and hot tub,
with the owner's settings behind a PIN.

- **Works with other setups than the author's:** pool and hot tub, pool only, a gas heater, a
  heat pump (with or without chilling), both, or neither. First-run setup reads what the panel
  reports and asks about the rest; everything is changeable later in Settings.
- **Guest controls:** the Hot Tub switch, Temp Control (Off, Maintain, High Heat or Heat, by
  what the pool has), set points within the owner's limits, the light and its color, and the
  switches the owner picks, grouped by Pool and Hot Tub, with the reason when one can't be used
  right now. Optional pool cover lock per switch, and a 6-hour weather forecast.
- **Owner features** behind `OWNER_PIN`: Settings, Advanced controls for every device on the
  panel, a read-only Equipment status, and printable QR codes. "Hot Tub" or "Spa", as you
  prefer.
- **Published image** for linux/amd64 and linux/arm64:
  `ghcr.io/kleintech/jandy-home-webui:1.0.0`. `compose.yaml` uses it, so trying the app
  no longer needs a clone or a build.
- **iaqualink-py 0.8.0 from PyPI** instead of a pinned git commit (0.8.0 has the chill set
  point fix the commit was pinned for). The app keeps the library from reading the salt cell
  on every refresh, which 0.8.0 started doing.
- **`k8s/` is a generic example** (the published image, a placeholder host, no Traefik
  specifics). The author's own deploy moved to `deploy/lab/`.

### Upgrading from an unreleased version

- The settings that moved into the page (`SPA_*`, `POOL_*`, `JANDY_*_DEVICE`, `WEATHER_*`,
  `POOL_COVER_HINT`) are ignored, and the log names any still set. See the README,
  "Upgrading from environment settings": save your Settings once **before** upgrading if
  you haven't yet.
- If you deployed from `k8s/`, it no longer has the author's hosts, registry or the short
  `http://pool/` redirect: keep your own overlay (see docs/kubernetes.md).
