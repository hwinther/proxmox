# Cluster backlog

Open work for the homelab clusters, checked against the live state on **2026-11-16**. Each item says what is true today, what to do, who must do it and when it counts as done. Items marked **host** need commands on a Proxmox host, which the owner runs.

Bigger pieces have their own plan under [`plans/`](plans/). Finished plans are not kept here; their history is in the merged PRs.

Edge/WAF items and game-server alert items live in the private-apps repo (`infra/backlog.md`), because they describe topology that stays out of this public repo.

When you finish or re-check an item, update it here in the same PR.

## Decide soon

### 1. Kyverno 1.20: cloned Secrets and owner references (watch)

- **State (2026-11-20):** Kyverno 1.20.0 (chart 3.10.0, #1045) runs on both clusters. The `check-legacy-policies` hook passed, `migrate-resources` completed, and PolicyReports still show the PolicyExceptions as `skip`. Upstream issue kyverno/kyverno#18671 says a GeneratingPolicy clone can inherit the source Secret's `ownerReferences` and get garbage-collected when the source is updated. Two clone sources are owned by CNPG: `postgres-test/cluttertestdb-app` and `postgres-test/testdb-app`. Their clones in `clutterstock-test` and `test-test` had no `ownerReferences` after the upgrade. Not tested: what happens when CNPG updates a source Secret, because that means changing a credential on purpose.
- **Do:** the next time CNPG rewrites one of those Secrets (a password rotation or a cluster rebuild in `postgres-test`), check that the clone still exists and has no `ownerReferences`. If it was deleted, the bug applies here; pin a fix version or drop the source's owner reference in the GeneratingPolicy.
- **Done when:** one source update has been observed, or upstream closes the issue with a fixed version that runs here.

### 2. Dependency review: does workload identity work on Dependabot PRs?

- **State:** `.github/workflows/dependency-review.yml` authenticates with workload identity federation; the `ANTHROPIC_API_KEY` secrets are deleted. Verified 2026-11-20 on three Renovate PRs, all green with a review comment: #1048 loki patch $0.10 (11 turns), #1045 kyverno minor $0.15 (16 turns), #970 kube-prometheus-stack major $0.15 (12 turns). Still open: GitHub treats Dependabot-triggered runs like fork runs, and the docs don't say whether they get an OIDC token.
- **Do:** when the next Dependabot PR under `clusters/` or `bases/` opens, check its `review` run. If the token request fails, either skip the job for `dependabot[bot]` or accept that those PRs get no review.
- **Done when:** one Dependabot run has shown whether OIDC works, and the workflow handles the answer.

## Node and host placement

### 5. Controller freezes behind `KubeAggregatedAPIDown`

- **State:** four times between 2026-11-10 and 2026-11-16 the host office-pve-amd had an IO stall of 3–4 minutes, the `k0s-prod01` VM froze, and the aggregated APIs were unavailable for a few minutes. Evidence is in Prometheus only (host PSI io, `proxmox_vm_pressureiofull_ratio`, apiserver scrape gaps). The cause on the host is unknown.
- **Do (host):** during or right after the next episode, collect `zpool iostat -w`, `zpool status`, the trim and scrub schedule and `dmesg` for the NVMe on office-pve-amd, and the etcd "slow disk" lines in `/var/log/k0s.log` on prod01.
- **Done when:** the cause is named in the `homelab-alert-triage` skill row, with a fix or a decision to accept it.

### 5a. Reserve memory for the control plane

- **State (2026-12-02):** 18:32-18:39 UTC `k0s-prod01` froze after a chart rollout recreated Loki and Alertmanager there. Before the rollout the 8 GiB VM had only ~1.3 GiB free. It had no swap. Load went to 63 and 112 processes were blocked. Major page faults went from 8 to 170/s. The VM's CPU went to 90 %, while host and VM IO pressure stayed near 0. The OOM killer never fired, and the API on 10.20.13.11 timed out until the taint manager evicted the pods. The controllers reserve no memory, so allocatable is the whole VM minus 100Mi. The memory that etcd, kube-apiserver and k0s use outside pods averaged 2.3-3.3 GiB.
- **Change in git:** `infra/k0s/production/k0s.yaml` has a `controller` worker profile with `systemReserved` 1Gi and `kubeReserved` 1536Mi. It takes effect only when the k0s service on prod01/02/03 runs with `--profile=controller`.
- **Rollout state (2026-12-02):**
  - Step 1 is done on all three. `worker-config-controller-1.36` exists; prod03, the leader, wrote it.
  - Step 2 is done on **prod02** (allocatable 8040576Ki → 5419136Ki) and **prod03** (16284888Ki → 13663448Ki).
  - **prod01 is left** until a ~2.1 GiB game server on it is switched off.
- **Do (owner, host-side), one controller at a time, with `scripts/k0s-reconverge-check.sh` giving GO between each restart:**
  1. Add the `workerProfiles` block to `/etc/k0s/k0s.yaml` on all three controllers, then restart k0s on each with stop, wait, start (see the restart note below). Only the leader writes the profile ConfigMap, so restart all three. Check it exists: `kubectl -n kube-system get cm worker-config-controller-1.36`.
  2. On each controller, add `--profile=controller` to the k0s service arguments. Check `grep command_args /etc/init.d/k0scontroller` first. Then restart the same way and wait for GO.
  3. Check: `kubectl get node <n> -o jsonpath='{.status.allocatable.memory}'` is about 2.5 GiB below capacity on the three controllers.
- **Restart note:** don't use `rc-service k0scontroller restart`. On prod02 OpenRC started the new k0s while the old one was still shutting down; the old one was slow because that node was the etcd leader. The new process exited with "another k0s process is still running", and the service stayed `stopped` until a manual start. Use `rc-service k0scontroller stop; while ps -o args | grep -q "[k]0s controller"; do sleep 2; done; rc-service k0scontroller start` instead. Don't test with `pgrep -f "k0s controller"` over ssh either: it matches the ssh `sh -c` command line itself.
- **Before step 2 on prod01:** a game server (~2.1 GiB) is still on prod01, and the pods there used ~4.6 GiB on average. The new cap is ~5.2 GiB. Do prod01 after the server is switched off, or move Loki or Alertmanager first.
- **Done when:** all three controllers report the reduced allocatable memory, and their live `/etc/k0s/k0s.yaml` matches the file in git.

### 6. Nightly IO alert on the backup host

- **State:** the PSI-based `NodeDiskIOSaturation` fires on pbs-ks every night from about 23:20 UTC for 15–120 minutes. It is a real stall on the two slow datastore disks, most likely PBS garbage collection or verify. The job is not confirmed.
- **Do:** the owner checks the PBS task log for that hour. Then either add a threshold or time-window exception for that host in `prometheusrule-node-disk.yaml`, or move the datastore to faster disks.
- **Done when:** the alert no longer fires nightly, or the rule documents why it may.

### 7a. prod05 runs an older kernel than the other nodes

- **State:** on 2026-11-17 `k0s-prod05` runs 6.18.48 and the other four run 6.18.58. If `apk upgrade` has already run on prod05 without a reboot, modules that were not loaded (nfsv4) cannot load, and this is the node that mounts the NAS.
- **Do (host):** compare `uname -r` with `ls /lib/modules` on prod05. If they differ, plan a reboot with the `k0s-node-maintenance` skill.
- **Done when:** all five nodes report the same kernel.

## Scheduling

### 7b. k0s node root disks hit DiskPressure before image GC runs

- **State (2026-11-26):** the k0s VMs have ~63 GB root disks (images and pod data on `/`). In the last week k0s-prod01, prod03 and prod04 each dropped to ~16-17 % free and sat in `DiskPressure` for ~4 minutes (prod04 17:50, prod03 17:58, prod01 21:36 UTC on 2026-11-25) until image GC freed space (prod03 went from 16 % to 67 % free). Kubelet's defaults collide: image GC starts at 85 % used, the `imagefs.available` eviction threshold is 15 % free, so a node reaches pressure exactly when GC starts. During prod03's window kubelet rejected the new traefik pod five times and the traefik HelmRelease upgrade timed out (fixed separately with `timeout: 15m`).
- **Do (owner, host-side):** either lower the GC thresholds below the eviction line, for example `imageGCHighThresholdPercent: 75` / `imageGCLowThresholdPercent: 65` in a k0s worker profile applied to the VM workers (see `infra/k0s/k0s.yaml.example` workerProfiles; the profile must reach the nodes and the workers restart), or grow the VM disks, or both. Check what fills the disk first (images vs pod logs vs emptyDir).
- **Done when:** no `kube_node_status_condition{condition="DiskPressure",status="true"}` for a month.

### 8. The 2-core NAS-adjacent node is nearly full

- **State (2026-12-02):** CPU requests prod04 94 % (3 cores since its move), prod02 89 %, prod05 85 %, prod03 69 %, prod01 15 %. Earlier the same day prod05 was at 100 % and prod02 at 99 %, and seven nightly backup pods had pended for 12–14 hours, because they are pinned to their app's node. Moving three small controllers to prod01 cleared them. prod01 has the CPU, but only about 1.3 GiB free memory (8 GiB VM).
- **Do:** find pods on prod05 that have no reason to be there (no NAS mount, no `topology.wsh.no/colocated-with` preference) and give them a node affinity away from it, in git. Don't change the backup affinity.
- **Taint applied 2026-11-17:** the soft `PreferNoSchedule` taint (`wsh.no/dedicated=truenas-colocated`) is on the node now. It is set by hand, not from git, and it evicts nothing.
- **Found 2026-11-17:** the NAS-adjacent apps ran on prod01 then. **On 2026-12-02 they are back on prod05**, next to a few generic Deployments and Prometheus.
- **Open decision (owner):** either bring the design back (move the generic Deployment pods off with `kubectl rollout restart`, then restart the NAS-adjacent apps so their preferred affinity returns them here; never move the RabbitMQ member by deleting it without checking the other two are healthy), or drop the colocation (remove the taint, the tolerations and the README section in private-apps).
- **Done when:** prod05 stays under about 60 % CPU requests after a reboot-and-rebalance cycle.

### 9. Containers without a memory request

- **State:** 69 running containers have no memory request: 29 in `ceph-csi-production`, 25 in `kube-system`, 15 in `observability-production`. The scheduler undercounts those nodes.
- **Do:** set requests in the HelmRelease values of ceph-csi and the observability charts (use the last week's `container_memory_working_set_bytes` p95). `kube-system` is mostly Cilium and k0s components: set Cilium's in `clusters/production/apps/cilium/helmrelease.yaml`, leave k0s-managed pods.
- **Done when:** the count is below 30 and the rest are k0s-managed.

## Networking

### 10. Cilium netkit datapath trial

- **State:** Cilium 1.20.4 runs as a Flux HelmRelease. The config-drift alert is in place. `bpf.datapathMode` is still the default (veth). All nodes run kernel 6.18.
- **Do:** first confirm in the Cilium docs for the running version that netkit works with `routingMode: tunnel` (VXLAN) and with the egress gateway. Then set `bpf.datapathMode: auto` in a PR and roll it in a quiet window; pods must be recreated to switch. Verify with the checklist in `infra/k0s/cilium-k0s-setup.md` plus egress SNAT.
- **Done when:** tried and kept, or tried and reverted with the reason noted here.

### 11. Cluster-wide baseline policy (later)

- **State:** every namespace carries three copies of the netpol baseline. Kubernetes `ClusterNetworkPolicy` (Baseline tier) could replace them with one object, but the API is alpha.
- **Do:** nothing until the API is beta. Then note that a Baseline tier also applies to `kube-system` unless excluded.

### 10a. Standing policy drops seen by Hubble

- **State (2026-11-16):** `hubble_drop_total{reason="POLICY_DENIED"}` shows a steady drop from kubescape to a non-pod destination (about 0.9 per second, since June) and a small one into one of the private-apps namespaces.
- **Do:** identify each flow with `hubble observe --verdict DROPPED -n <namespace>`, then allow it or note here why the drop is wanted.
- **Done when:** both are allowed or documented.

## Policy and supply chain

### 12. Re-survey policy report noise

- **State:** the 2026-10-03 survey listed noisy results, but all policies have since moved to the CEL policy types, and the trusted-sources policy already accepts the SSH-over-443 URL. The old list is not valid any more. Known since before 2026-11-20: the only `error` results in production (6) come from the MutatingPolicy `suspend-pbs-backup-when-hibernated`. Background reporting evaluates its `.spec.suspend` patch against the StatefulSet trigger instead of the target CronJob ("field not declared in schema"). The mutation itself works: the CronJobs of scaled-to-0 game servers are suspended.
- **Do:** list failing PolicyReport results per policy (`kubectl get policyreport -A -o json`), group them, and fix or except the top three sources. System DaemonSets (Cilium, ceph-csi, node-exporter) are expected to fail the pod-security style checks.
- **Done when:** a short current list is written here.

### 13. Audit-mode signature policy for third-party images

- **State:** first-party images are verified at admission. A spot check of 47 third-party images on 2026-10-27 found keyless cosign signatures or attestations on Cilium, the Flux controllers, cert-manager, trust-manager, prometheus-operator, otel-collector-contrib, the CNPG operator and its postgresql image, Kyverno, policy-reporter, kubescape and headlamp. The observability stack, ceph-csi, the k0s images, Authelia and most community images had none.
- **Do:** add one `ImageValidatingPolicy` in **Audit** for the signed set, each entry pinned to the vendor's signer identity (for example the vendor's release workflow on `refs/tags/v*`). Never Deny on cluster-critical images (CNI, admission controller, Flux, DNS, CSI): a failed verification would block the cluster's own recovery. Re-check the list with `cosign verify` before writing it; it is three weeks old. For the unsigned majority the controls stay digest pinning and in-cluster scanning.
- **Done when:** the policy reports results for the signed set and nothing is blocked.

### 13a. Digest pins in git for our own images

- **Decision (owner, 2026-11-17):** our own images are pinned by digest in git and verified for signature and attestations; third-party images get an exception only with a good reason.
- **State:** one first-party image and 13 third-party image lines carry `tag@sha256` today. The rest of the first-party images are tag-only, and the admission policy runs with `verifyDigest: false` and adds the digest itself. App manifests that come from OCI artifacts are rendered in the app repos, so the pin has to be produced there.
- **Do:** first write down how the pin is produced and kept current: the release workflow that renders the manifests artifact writes `tag@sha256`, and Renovate or Dependabot must move tag and digest together. Then convert one app end to end, check that the policy still admits it with `verifyDigest: true` for that image, and roll out. List the third-party images that stay unpinned or unverified, each with its reason.
- **Done when:** every first-party image reference in git has a digest, and the exceptions list exists.

### 13c. wsh-rtl-sdr embedded SBOM misleads Grype

- **State:** the readsb and ais-catcher images ship a build-stage CycloneDX SBOM (`/usr/share/sbom/*.cdx.json`) that lists Alpine packages (zlib 1.4-r0), while the runtime base is Debian 13. Grype matches those apk packages against Debian data and reports every old zlib CVE as critical. The four zlib CVEs are suppressed for these two images in `bases/kubescape-exceptions/cluster-security-exceptions.yaml` (`wsh-rtl-sdr-sbom-zlib-false-positive`). The next mismatched package will show up again.
- **Do:** in the wsh-rtl-sdr repo, make the embedded SBOM match what scanners should see. For example, store it outside the paths Syft catalogs, or give its components a purl without the `distro=alpine` qualifier as generic/static components. Rebuild, then confirm Kubescape no longer reports zlib for those images, and remove the exception.
- **Done when:** the exception is gone and no Alpine packages show up in the Debian-based images' vulnerability manifests.

### 13b. Leftovers after removing mqttui (owner)

- **State:** the mqttui web inspector was removed from `mosquitto-production` on 2026-11-20 (unmaintained since 2026-03; its image carried 155 critical CVEs). Flux prunes the Deployment, route and policies. Two things Flux does not own stay behind.
- **Do (owner):** delete the `mqttui-mqtt` Secret in `mosquitto-production`, and remove the `mqttui` user from the broker password file by regenerating the `mosquitto-auth` Secret without it (see `mosquitto-secrets.md`). Drop the `mqtt.mgmt.wsh.no` entry from the mgmt front-end if it has one.
- **Done when:** no `mqttui` user or Secret is left.

### 14. Promotion and rollback of the pinned production app, untested paths

- **State (as of 2026-10-29, not re-checked):** the approval-gated `promote.yml` flow had only been run in sign-only mode. A real forward promotion PR and a rollback had not been exercised.
- **Do:** check the app repo's `promote.yml` run history. If a forward promotion and a rollback have both run since, remove this item.

## Data

### 15. Postgres continuous archiving (on hold)

- **State:** CNPG `spec.backup` is empty on all clusters. Data is covered by PBS dump jobs; there is no point-in-time recovery, and a standby can wedge in `pg_rewind` after an unplanned failover.
- **Do:** nothing unless the owner asks. It needs object storage first (Ceph RGW was deferred).
- **Note:** a CNPG chart bump restarts every instance, the primary in place, so expect a few minutes without the database.

## Monitoring

### 17. Unbound on OPNsense (guest-network resolver)

- **State (2026-11-21):** guest and other non-LAN networks resolve through Unbound on OPNsense. No Unbound metrics reach Prometheus; OPNsense logs arrive in Loki as one `service_name="opnsense"` stream.
- **Do:** find out whether the OPNsense version in use can expose Unbound statistics to Prometheus (plugin or built-in exporter), then scrape it and add an Unbound row to the DNS dashboard.
- **Done when:** guest-network query rate and SERVFAIL share are on the dashboard, or this item records why it is not possible.

### 18. IRC server metrics beyond up/down

- **State (2026-11-21):** the `external-irc` Probe checks that charybdis on abyss and dns-master (odyssey) answers on 6697 with a valid cert. charybdis is not a systemd unit there, so `node_systemd_unit_state` does not see it, and there are no user or channel counts.
- **Do:** if user/channel counts are wanted, pick a small exporter that connects as a client and parses `LUSERS` (251/254/265/266), or a node-exporter textfile script on each host. The owner installs it on the hosts; scrape over the tunnel like the bind exporter (new port in the OPNsense `PrometheusNodeExporterPorts` alias).
- **Done when:** local/global users and channels per server are in Prometheus, or the owner decides up/down is enough.

### 18a. OPNsense syslog: single node, UDP, no dashboard for filterlog

- **State (2026-11-25):** OPNsense sends remote syslog (nginx/NAXSI, and `filterlog` once enabled on the OPNsense side) over UDP to the `obs-otel-syslog-nodeport` NodePort on one fixed node address. When that node is down or rebooting, the records are lost without a trace. `filterlog` is parsed into its own stream (`service_name="opnsense-filterlog"`) with a `opnsense_filterlog_records_total` counter, but no dashboard or alert uses it yet, and blocked WAN sources are not geo-enriched.
- **Do:** give the syslog entry point a stable address (a Cilium LoadBalancer IP, like the MQTT VIP) or one OPNsense destination per node; add a firewall row to a dashboard (blocks per interface, top blocked sources and ports, hits per rule label); consider the `geoip` processor on `logs/filterlog` for WAN blocks once the volume is known.
- **Done when:** a node reboot does not drop OPNsense logs, and the firewall log has a dashboard row.

## Parked by the owner

Don't start these without being asked.

- **SDR hardware variants beyond RTL-SDR:** wait until there is a real device to test. The approach is per-variant image tags from one Dockerfile plus a device-plugin entry.
- **Native arm64 runners for image builds:** build time is not a problem today.
- **Ceph cephx step 2:** see [`plans/ceph-cephx-aes256k-step2.md`](plans/ceph-cephx-aes256k-step2.md); waits for kernel 7.0 on every node.

## Plans

| Plan | State |
|---|---|
| [Secrets: OpenBao + External Secrets](plans/openbao-eso.md) | Next platform item. Three decisions needed before any work. |
| [Ceph cephx aes256k, step 2](plans/ceph-cephx-aes256k-step2.md) | Parked until every node runs kernel 7.0 (earliest about 2027-05). |
