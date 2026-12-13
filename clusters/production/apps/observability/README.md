# Observability stack (production)

Namespace: **`observability-production`**. Flux installs **kube-prometheus-stack** (Prometheus Operator, Prometheus with OTLP + remote-write receiver, Grafana, Alertmanager, node-exporter, kube-state-metrics), **Loki** (SingleBinary + MinIO on Ceph), **Tempo** (Ceph PVC), and the **OpenTelemetry Collector** (contrib).

## Prerequisites

- **Ceph RBD** StorageClass `ceph-rbd` and secret `csi-rbd-secret` (see [`../ceph-csi/`](../ceph-csi/README.md)).
- **DNS** for management ingresses: `grafana.mgmt.wsh.no`, `otel.mgmt.wsh.no`, `alertmanager.mgmt.wsh.no` (see [`../../README.md`](../../README.md)).

## In-cluster endpoints (apps)

| Signal                        | Endpoint                                                                                       |
| ----------------------------- | ---------------------------------------------------------------------------------------------- |
| OTLP gRPC                     | `obs-otel-collector.observability-production.svc.cluster.local:4317`                           |
| OTLP HTTP                     | `http://obs-otel-collector.observability-production.svc.cluster.local:4318`                    |
| OTLP HTTP (via ingress)       | `https://otel.mgmt.wsh.no` (path `/v1/traces`, etc.)                                           |
| Prometheus                    | `http://obs-kps-kube-prometheus-st-prometheus.observability-production.svc.cluster.local:9090` |
| Prometheus remote_write (LAN) | `http://<any-prod-node-ip>:30081/api/v1/write` (Service `obs-kps-prometheus-nodeport`)         |
| Loki push (LAN)               | `http://<any-prod-node-ip>:30080` (Service `obs-loki-gateway-nodeport`)                        |

## Grafana

- **Ingress:** `grafana.mgmt.wsh.no` → Service `obs-kps-grafana:80`.
- **Login:** user `admin`; password in Secret `obs-kps-grafana` (chart-generated unless set in values).
- **Datasources:** Prometheus (default from stack), Loki, Tempo (see `kube-prometheus-stack-helmrelease.yaml` `grafana.additionalDataSources`).
- **Dashboards:** stock kube-prometheus-stack Grafana dashboards plus **ASP.NET Core OTEL** (`dashboards/aspnet-core-otel.json` → ConfigMap `grafana-dashboard-aspnet-otel`, sidecar label `grafana_dashboard=1`) and **CloudNativePG** (`dashboards/cnpg-cluster.json` from [Grafana dashboard 20417](https://grafana.com/grafana/dashboards/20417-cloudnativepg/) → ConfigMap `grafana-dashboard-cnpg-cluster`).
- **Postgres (CloudNative-PG):** Prometheus scrapes each `Cluster` via `additionalPodMonitors` on port **`metrics`** (9187). NetworkPolicies on **`postgres-test`** / **`postgres-production`** allow **`observability-production`** → **9187/tcp** so the Prometheus pod can reach the exporter.

## Ceph (Proxmox-managed cluster)

Dashboard `dashboards/ceph-cluster.json` ([Grafana dashboard 2842](https://grafana.com/grafana/dashboards/2842-ceph-cluster/), revision 18) → ConfigMap `grafana-dashboard-ceph-cluster`. Prometheus scrapes `ceph-mgr` via the static `ceph` job in `kube-prometheus-stack-helmrelease.yaml` (`additionalScrapeConfigs`, targets `10.20.4.{18,20,34}:9283`). Standby mgrs return an empty 200; only the active mgr returns metrics, and failover is automatic.

Two one-time settings on a Proxmox node before this works:

```
ceph mgr module enable prometheus            # exposes /metrics on :9283 — off by default
ceph config set mgr mgr/prometheus/exclude_perf_counters false   # IOPS / Cluster Throughput / OSD Type Count panels need OSD + BlueStore perf counters, which are excluded by default since Pacific
```

The perf-counters flag adds ~50 series per OSD; fine at homelab scale, the upstream warning only applies to clusters with hundreds of OSDs.

## Host exporters (bare-metal Proxmox / PBS)

The physical hosts run `smartctl_exporter` (`:9633`) and `node-exporter` (`:9100`) as plain systemd services, scraped via the static `smartctl` / `node-exporter-pve` jobs in `kube-prometheus-stack-helmrelease.yaml`. The `node-exporter-pve` job is relabeled to `job=node-exporter` so the stock `Node*` rules and Grafana node dashboards cover the bare metal (CPU/host filesystem/memory/NIC errors), not just the k0s VMs. Install + firewall runbook: [`host-exporters.md`](host-exporters.md).

## Helm releases

| HelmRelease          | Purpose                                             |
| -------------------- | --------------------------------------------------- |
| `obs-kps`            | kube-prometheus-stack                               |
| `obs-loki`           | Loki + gateway + MinIO                              |
| `obs-tempo`          | Tempo + metrics generator → Prometheus remote_write |
| `obs-otel-collector` | OTLP → Tempo / Loki / Prometheus OTLP               |
| `obs-alloy`          | DaemonSet: container logs from every node → Loki    |

Pod logs in Loki: `{job="kubernetes-pods", namespace="<ns>"}`, with the labels `pod`, `container`, `node` and `app` (`app.kubernetes.io/name`). Kept 14 days. Node journals, Proxmox hosts and PBS are not collected yet (`docs/backlog.md`).

### Where are the Deployments?

In **`obs-loki`**, the Loki **SingleBinary** process is a **StatefulSet** named **`obs-loki`**, not a Deployment. You should see **`obs-loki-gateway`** as a **Deployment**, plus StatefulSets **`obs-loki`**, **`obs-loki-minio`**, **`obs-loki-results-cache`**. Use:

`kubectl get deploy,sts,pods -n observability-production`

**kube-prometheus-stack** also creates many **StatefulSets** (Prometheus, Alertmanager) and **DaemonSets** (node-exporter), not only Deployments.

## Edge security (CrowdSec + NAXSI)

Dashboard `dashboards/edge-security.json` (uid `edge-security`): CrowdSec metrics via the `crowdsec` / `crowdsec-firewall-bouncer` scrape jobs, CrowdSec logs via the Loki NodePort, and syslog (UDP, RFC5424) → NodePort **`:30514`** (`obs-otel-syslog-nodeport`) → OTel collector `syslog` receiver → Loki (`service_name` label). Alerts in `prometheusrule-crowdsec.yaml` — `CrowdsecScrapeDown` exists because a dead source would otherwise render the dashboard as "no attacks". Loki keeps the security streams for **90d** (`retention_stream`); everything else stays on the 14d default.

Host-side setup and topology are documented in the **private-apps repo** (`infra/crowdsec-vps/`).

OPNsense firewall log (pf `filterlog`) uses the same syslog port but its own pipeline (`logs/filterlog`) and stream, `service_name="opnsense-filterlog"`, on the 14d default retention. Each record carries the parsed CSV fields as structured metadata (`fw_action`, `fw_interface`, `fw_direction`, `fw_rule_label`, `source_address`, `destination_address`, `destination_port`, ...), and the `count` connector exports `opnsense_filterlog_records_total{fw_interface,fw_action,fw_direction}` to Prometheus. Only rules with logging enabled produce records, so OPNsense decides the volume. To turn it on, add `filterlog` to the program list of the remote syslog destination in OPNsense (System > Settings > Logging > Remote), or create a second destination for it.

Example: `{service_name="opnsense-filterlog"} | fw_action="block" | fw_interface="vtnet1"`.

## OTel collector metrics

Prometheus scrapes the collector self-metrics via **additionalServiceMonitors** in `obs-kps` (Service port name `metrics`, `:8888`).

## CORS (browser OTLP)

Middleware `otel-cors` in this namespace; allowlist includes `https://clutterstock.wsh.no` and `https://test.test.wsh.no`. **`accessControlAllowHeaders`** includes `Content-Type`, `Authorization`, and W3C trace headers (`traceparent`, `tracestate`, `baggage`) so browsers are not blocked from sending them on cross-origin OTLP POSTs to `otel.mgmt.wsh.no`.

Serving the app API under the **same host** as the UI (e.g. `/api/*` on `clutterstock.wsh.no`) avoids CORS for **app HTTP** calls and their trace propagation; **OTLP export** to the collector hostname is still cross-origin and stays covered by this middleware. Extend `observability-ingress.yaml` for more origins.

## Homepage (`mgmt.wsh.no`)

- **Kubernetes widget** (cluster/node CPU and memory) needs the **metrics.k8s.io** API. k0s ships **metrics-server** in `kube-system` by default — do **not** install a second copy via Helm (name collisions / reconcile failures). If `kubectl top nodes` works, the widget should too; if metrics scrape fails, patch the k0s **metrics-server** Deployment args (e.g. `--kubelet-insecure-tls`) per [`infra/k0s/cilium-k0s-setup.md`](../../../infra/k0s/cilium-k0s-setup.md).
- **Ingress-derived pod status** uses pod labels. For the OpenTelemetry ingress, **`gethomepage.dev/pod-selector`** must match the collector pods (e.g. `app.kubernetes.io/instance=obs-otel-collector`), not the Ingress resource name. The same applies when one Ingress backs several apps (e.g. Clutterstock UI + API): use a selector that matches all relevant pods, such as `app in (clutterstock-frontend, clutterstock-api)`.
