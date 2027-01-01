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

### 2a. Authelia chart: values schema validation is off (new 2026-12-19)

- **State (2026-12-19):** the authelia HelmRelease failed every upgrade from 2026-12-17 18:56 UTC with `external schema $ref resolution is not supported: https://charts.authelia.com/definitions.json`. The chart was unchanged (0.11.23, the newest); the first values change after the Flux v2.10.2 upgrade (#1219) was the SearXNG access rules (#1242), which therefore never reached the running pod. `disableSchemaValidation: true` is now set for install and upgrade, so a typo in the values is no longer caught by the schema.
- **Do:** on each authelia chart bump, check whether `values.schema.json` still has the external `$ref`. When it does not, remove both flags. Not checked: whether other charts in the clusters have an external `$ref` and will fail the same way on their next values change.
- **Done when:** the flags are gone and an upgrade passes with validation on.

## Node and host placement

### 5. Controller freezes behind `KubeAggregatedAPIDown`

- **State:** four times between 2026-11-10 and 2026-11-16 the host office-pve-amd had an IO stall of 3–4 minutes, the `k0s-prod01` VM froze, and the aggregated APIs were unavailable for a few minutes. Evidence is in Prometheus only (host PSI io, `proxmox_vm_pressureiofull_ratio`, apiserver scrape gaps). The cause on the host is unknown.
- **Do (host):** during or right after the next episode, collect `zpool iostat -w`, `zpool status`, the trim and scrub schedule and `dmesg` for the NVMe on office-pve-amd, and the etcd "slow disk" lines in `/var/log/k0s.log` on prod01.
- **Done when:** the cause is named in the `homelab-alert-triage` skill row, with a fix or a decision to accept it.

### 5b. k0s-prod01 freezes when memory runs out

- **State (2026-12-06):** prod01 froze for ~7 minutes on 2026-12-02 and again on 2026-12-06 from 10:40 to 10:47 UTC.
  - The signature both times: load 184, 144 blocked processes, VM IO pressure 0, and a node-exporter gap.
  - The `controller` worker profile (systemReserved/kubeReserved) was live the second time.
  - Before the second freeze, prod01 had 1.85 GB MemAvailable and 300–800 major page faults/s, so it was already near thrashing. The trigger was a ~375 MB preview pod (skylens nightly) scheduled onto it.
  - Memory requests were 61 % and limits 180 %.
  - Loki and Alertmanager had been on prod01 since 2026-12-02. They now have a preferred affinity away from the controllers and from the 8 GiB controllers prod01 and prod02 (#1185, #1186 and the follow-up).
- **State (2026-12-19):** memory requests on prod01 are 5122 of 5290 Mi allocatable (97 %), major page faults are ~290/s (peak ~400/s over three days) and MemAvailable is 1.6–2.0 GB. On 2026-12-15 between 12:31 and 13:33 UTC about 1.2 Gi of requests landed there: one instance each of the three CNPG clusters, the CNPG operator, piper and an Alloy pod. From the next night the home-assistant and node-red backups (256Mi requests, pinned to prod01 by podAffinity) stayed Pending, and four nightly runs of each were skipped before anyone looked. Their requests are now 128Mi, which fits in the 168 Mi that is free; one more pod on prod01 blocks them again.
- **State (2026-12-22):** `NodeMemoryMajorPagesFaults` (>500/s for 15 min) fired on prod01 at 20:52 UTC, with no freeze (load 1.2, nothing blocked).
  - The baseline went from ~100/s to ~290/s on 2026-12-17 at 19:30 UTC, when the redisinsight pods restarted onto prod01. Their memory did not change, so the node was already at the edge.
  - It rose to ~620/s after the Dependabot batch at 20:06 UTC restarted Home Assistant, node-red and piper there.
  - Pods cause only ~64 faults/s. The rest is host processes: apiserver RSS grew from 1.3 to 1.67 GiB in a week, and memory used outside pods (~2.7 GiB) is above the 2.5 GiB the controller profile reserves. The active file cache is ~0.5 GiB.
  - The largest pods there were Home Assistant (~650 MiB, request 512Mi) and Grafana (~600 MiB, request 256Mi). Grafana now prefers to stay off prod01 and prod02 like Loki and Alertmanager, and both requests match real use (Grafana 640Mi, HA 768Mi).
- **State (2026-12-25):** prod01 froze again for ~14 minutes, 01:00-01:14 UTC, with Grafana and Home Assistant already moved away.
  - Same signature: load 160-185, 150-180 blocked processes, node-exporter gaps, almost no IO or memory pressure on the Proxmox host, no reboot.
  - Before it, prod01 had ~1.6 GiB MemAvailable and 560-920 major page faults/s. About 30 pods restarted. Afterwards it has 2.7-2.9 GiB available and few faults, so moving pods only buys days.
- **State (2027-01-01):** requests on prod01 were 5276 of 5290 Mi, after one pbs-browser and two adminer pods moved there on 2026-12-31. Four backup pods stayed Pending for 15-18 hours (item 8a) until Headlamp was restarted onto another node. Headlamp, adminer and pbs-browser now prefer to stay off prod01 and prod02.
- **Do:**
  - raise prod01 from 8 to 12 GiB (host-side, owner): drain it, shut the VM down, set the memory, start it, uncordon. The host has had ~12 GiB free since 2026-12-14, so ~8 GiB is left. It has no swap, and its two 31 GiB desktop VMs cannot run at the same time as each other, before or after this change.
  - afterwards allocatable grows by 4 GiB too, so check that new pods do not fill it. If they do, raise the `controller` profile reservation (2.5 GiB; ~2.7 GiB was used outside pods on 2026-12-22).
  - consider the same for prod02 (~2 GiB available; its host has ~19 GiB free).
  - check that obs-loki-0 and Alertmanager stay off prod01. The control-plane term alone sent them back to prod01: prod04 is at 99 % CPU requests, and prod05's PreferNoSchedule taint outscores a preferred affinity. A hostname term now avoids prod01 and prod02 (both 8 GiB; on prod02 the page faults went to ~145/s within minutes), so they go to prod03 (16 GiB).
  - watch `rate(node_vmstat_pgmajfault{instance=~"k0s-prod01.*"}[5m])`.
  - if it stays above ~100/s, give the preview envs (and other memory-heavy Deployments) the same affinity, or raise the requests of the pods that run there to their real use.
- **Done when:** no node-exporter gap on a controller for a month.

### 5c. Kyverno restarts when k0s-prod02 is saturated

- **State (2026-12-24):** three of the four Kyverno controllers ran on prod02 (2 vCPU, 8 GiB, also a control-plane node).
  - The background controller restarted 141 times in 19 days. The last one lost its leader lease because a renewal against the API server timed out. It also peaks at 340-470 MiB RSS in every run and was OOMKilled at least once at 512Mi.
  - The admission controller restarted 9 times in about 18 days. The last one was killed by the liveness probe while it verified image signatures for several app rollouts at once.
  - prod02 was at 94-99 % CPU around both. Of the last 23 background restarts, 11 had it at 97 % or more, so saturation does not explain all of them.
  - All four controllers now prefer to stay off prod01 and prod02, the admission liveness probe is more patient, and both memory limits are higher.
- **State (2026-12-25, 35 hours after the change):** admission restarted once, background and cleanup three times each, reports never. All exits were clean (exit 0).
  - 2026-12-24 21:02 UTC: admission, background and cleanup together, while prod03 was busy (CPU up to 76 %, load 17.6).
  - 2026-12-25 01:00 UTC: background and cleanup, as prod01 froze (item 5b).
  - 2026-12-25 14:47 UTC: background and cleanup, with no node above ~50 % CPU in the 5-minute averages. The cilium-operator, a ceph-csi provisioner and kube-state-metrics restarted in the same quarter of an hour.
  - The background controller peaked at 569 MiB, above the old 512Mi limit. Cleanup still runs on prod02.
- **Cause of the joint restarts (2026-12-26):** etcd answered too slowly, so the controllers could not renew their leader lease and exited on purpose (`etcdserver: request timed out`, then `Failed to renew lease`).
  - Most likely trigger: two game servers on prod03 verified 2.2 GB of files each, at the same moment, every 15 minutes. Both the 21:02 and the 14:47 stop came 1-2 minutes after such a check, with the prod03 system disk 95-97 % busy.
  - Over a week, 9 of 27 minutes with terminated API requests on prod03 fell in that one minute of the quarter (about 2 expected by chance).
  - It does not explain most earlier restarts: 16 of 97 in 14 days fell in that minute, against 6-7 by chance.
- **Do:**
  - after the update checks are spread out (private repo, 2026-12-26), check that API server terminations on prod03 no longer cluster in one minute of the quarter: `increase(apiserver_request_terminations_total{instance="10.20.13.13:6443"}[1m])`.
  - if etcd still times out, keep disk-heavy pods off the controllers or give etcd on prod03 its own disk. The CI runner VM is on the same host; whether it contributes is not checked.
  - compare the restart rate after a week (it was 3-12 per day for the background controller).
  - if the admission controller still restarts, run two replicas. It uses hostNetwork, so they need separate nodes.
  - merge app bumps a few at a time until this is confirmed.
- **Done when:** no Kyverno controller restarts for a week.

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

### 8a. A Pending backup pod blocks every later run (new 2026-12-19)

- **State (2026-12-19):** the PVC backups are pinned to their app's node, use `concurrencyPolicy: Forbid` and have no `activeDeadlineSeconds`. A pod that cannot be scheduled keeps its Job active, so the CronJob skips every later run without failing anything. This happened for 12–14 hours on 2026-12-02 (item 8) and for more than three days from 2026-12-16 (item 5b). Not checked: whether any alert covers a backup CronJob whose last success is old.
- **State (2027-01-01):** it happened again to four backups (item 5b). `KubeJobNotCompleted` fired for each, 12 hours after the Job was created, so a stuck Job does raise an alert. The Jobs finished once memory was free; no later run was skipped.
- **Change (2027-01-01):** every backup CronJob has `activeDeadlineSeconds: 3600` (the slowest run in 20 days took 74 seconds). A stuck Job now fails after an hour, `KubeJobFailed` fires 15 minutes later and the next night starts a fresh pod. The missed backup is not retried by itself; once the cause is fixed, run it with `kubectl create job --from=cronjob/<name>`.
- **Do:** add an alert on `time() - kube_cronjob_status_last_successful_time` for the `*-pbs-backup` CronJobs that are not suspended. Then move memory off prod01 (item 5b), which is the cause.
- **Done when:** a backup pod that cannot be scheduled raises an alert within a day and does not block the following night.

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

### 13d. ASP.NET Core 11 exception until NVD fixes its range (new 2026-12-31)

- **State:** NVD lists every ASP.NET Core version above 11.0.0 as affected by CVE-2026-88092, while Microsoft fixed it in 11.0.0-rc.2. Kubescape therefore reports one critical CVE in each .NET 11 API image. It is suppressed for our .NET 11 images in `bases/kubescape-exceptions/cluster-security-exceptions.yaml` (`aspnetcore-11-nvd-range-false-positive`). The exception cannot expire by itself, because Grype already reports the CVE as fixed for the older release lines.
- **Do:** check the CPE ranges on the NVD page now and then. A new .NET 11 image outside the list will show the same finding.
- **Done when:** NVD has an upper bound for 11.0 and the exception is removed.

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

## Home Assistant voice

### 16. Wyoming STT/TTS for the Assist pipeline (new 2026-12-02)

- **State (2026-12-03):** `wyoming-production` runs `wyoming-whisper` (NbAiLab/nb-whisper-small, int8, CPU) and `wyoming-piper` (Norwegian voice), reachable only from the HA pod. Both run fine as uid 1000; the model (926 MB) and voice are cached on the PVCs, and HA has both Wyoming integrations. A round trip from the HA pod (Piper speaks a 2.6 s sentence, Whisper transcribes it) took 0.9 s for TTS but 6.5-7 s for STT on prod02 (2 vCPU). The whisper Deployment now prefers prod03, then prod04.
- **Do:** after the move, re-run the round trip and time a few real commands from the phone app. If small is too inaccurate, try `NbAiLab/nb-whisper-medium` (about 3x CPU). If CPU latency is still too high, the fallback is a GPU node VM (passthrough, NVIDIA toolkit configured for k0s's containerd path).
- **Later:** an ESPHome voice satellite needs HA -> device:6053 (covered by HA's world egress) and device -> HA's internal URL for TTS audio.
- **Done when:** a spoken command from the phone app returns in about 2 seconds or less with correct Norwegian text.

### 16a. One software archive on the NAS

- **State (2026-12-25):** dataset, folders and exports exist, with inheritable ACLs so files written over NFS stay readable; the seeding client keeps its torrents in `torrent/`; sources are mirrored under `mirror/`; `incoming/` is sorted; the lab PVE node and the CI runner mount it read-only. Step 5 (link trees) is done for its three consumers: the lab PVE node's local ISOs (42 of 75 are links), a new `mirror` PVE storage on that node (33 links from `os/`, `apps/` and `drivers/`, via `wsh-lab mirror sync`), and the runner's `iso/` (119 files, 37.58 GiB, linked; a lab container booted the Solaris 2.6 CD through its link). See [`plans/software-archive.md`](plans/software-archive.md), steps 5 and 6.
- **Do:**
  - Step 6, with the owner's yes for each place: the candidates and sizes are in the plan (unpacked Solaris/SunOS images on the runner, 2.90 GiB; the old `dos_drivers.iso` on both hosts; a few superseded lab builds).
  - Copy into the archive what only the hosts have: the runner's `iso/other-os/` (104 files, 11.37 GiB) and `sunos_4.1.4_install.iso`; the lab PVE node's retail discs, NetBSD 9.3 and Alpine 3.19. Then run `links` again for both.
  - Write recipes for the DOS and Windows 95 games discs (`scripts/build_iso.py`; the drivers disc has one).
  - Boot the recipe-built drivers disc (`drivers/dos/dos_drivers.iso`) in DOS and Windows 9x, then replace the runner's and the lab node's old `dos_drivers.iso` with it (a link under the same name, so VM configs keep working).
  - wsh-pve: `e2e/sparc/toolchain/guest*.sh` bind `/mnt/os/iso` without the archive mount (low risk: they boot a disc from `$G`). `sparc-lab-lemu.yml` passes `$ISO_DIR` to `media_mounts.py` since wsh-pve #862.
- **Done when:** each consumer reads only links into the archive for media the archive has, and the owner has decided on every step 6 candidate.

### 16b. SearXNG for people and agents (new 2026-12-17)

- **State:** `searxng-production` serves `search.wsh.no` (Authelia two-factor) and `search.mgmt.wsh.no` (no login from 10.20.0.0/16, deny otherwise; Traefik rate limit 30/min per IP). JSON output is on for agents. Results from about 2,200 AI-content domains are removed by default (hostnames plugin, `config/noai-hosts.yml` from `scripts/searxng_noai_hosts.py`). Opt out: Preferences in the browser, `&disabled_plugins=hostnames` for agents. Engines are the image defaults; without keys, Google, Bing, Brave web, Qwant, Startpage and Mojeek are disabled or blocked from one residential IP.
- **Do:**
  - After deploy, check `/stats` and the `searxng_engines_*` series for a week. Disable engines that keep failing.
  - Open the keyed-engines PR: Brave Search API, with the dashboard's monthly limit at $0 and no auto-reload, so it stops when the $5 credit is gone; optionally Marginalia. The keys need the init container to template them from the Secret.
  - Check whether Dependabot bumps the date-based image tag (`2026.12.16-8394d4f5b`); if not, bump by hand or move the image to Renovate.
- **Done when:** agents use `search.mgmt.wsh.no`, and the engine statistics show which engines earn their place.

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

### 18b. Image digest diff: first real Dependabot run (new 2026-12-09)

- **State (2026-12-09):** `image-digest-diff.yml` calls the reusable `image-digest-diff.yml` (reusable-workflows v2.53.0). On each PR that changes an `image@sha256` pin it comments the OS package changes (apk/dpkg), the Python package changes (pip metadata), image config changes and a Grype comparison of the old and new image: counts per severity and the findings the bump fixes and introduces. Grype scans the whole image, so Go modules and npm packages are covered for vulnerabilities, though only OS and Python packages are listed by version. A smoke run against #1200 worked (no findings fixed or introduced). This repo scans no images on main, so there is no Grype DB cache and each run downloads the DB (about a minute). Not yet seen on a real Dependabot run.
- **Do:** check the next Dependabot digest PR (or #1200 after a rebase), including that its token may post the comment.
- **Done when:** one Dependabot digest PR has the comment.

### 18c. Pod logs in Loki: verify the noise filter and write alerts (new 2026-12-13)

- **State (2026-12-14):** the `obs-alloy` DaemonSet (`clusters/production/apps/observability/alloy-helmrelease.yaml`, merged 2026-12-13) has shipped a full day of pod logs with `job="kubernetes-pods"`. The rollout check passed:
  - Volume: 526 MB/day uncompressed in Loki (Alloy sent 580 MB including labels), 133 streams over 24h.
  - By node: prod03 180 MB, prod04 126 MB, prod02 116 MB, prod01 61 MB, prod05 43 MB.
  - By namespace: kube-system 283 MB, observability 118 MB (gateway nginx 57, OTel collector 35, Loki 19), flux-system 31, kubescape 19, ceph-csi 15, kyverno 11, everything else under 10 MB each.
  - **`konnectivity-agent` alone is 282 MB/day (54 %)**, nearly all info-level `"received DATA"` and `"write to remote"` lines per tunnelled request; 159 MB of it is on prod03.
  - Loki peaked at 860 MiB of its 1536Mi limit, with no restarts. Alloy peaked at 320 MiB of 512Mi (prod05), with no restarts, no warn or error lines in the last hour and `loki_write_dropped_entries_total` unchanged.
  - MinIO (`obs-minio-data`): 870 MB used of 19.5 GiB. Growth was 126 MB in the last day against 50 MB the day before, so pod logs add about 75 MB/day compressed, roughly 1 GB at 14 days' retention.
- **Change (2026-12-14):** `loki.process` now drops konnectivity-agent info lines (klog `I…`) and keeps its warnings and errors. Measured over the same day, that leaves about 10 KB/day from it. `prometheusrule-alloy.yaml` alerts on `loki_write_dropped_entries_total` increasing (per pod and reason) and on unavailable `obs-alloy` pods.
- **Do:**
  - A day after the change, check `sum(bytes_over_time({container="konnectivity-agent"}[24h]))` and `loki_process_dropped_lines_total{reason="konnectivity_info"}`, and check that the `alloy` rule group is loaded in Prometheus.
  - Optionally lower the Loki ingest limits (raised to 10/20 MB/s for the first start) back towards the defaults; the steady rate is about 6 KB/s.
- **Done when:** konnectivity-agent is below 10 MB/day in Loki and the alert rules are loaded.

### 18d. Node logs from the k0s VMs (new 2026-12-13)

- **State (2026-12-13):** the k0s node VMs run Alpine with OpenRC, so there is no journald. kubelet, containerd and k0s write to files under `/var/log` (for example `/var/log/k0s.log`), and kernel messages (OOM kills inside the guest, CSI, NFS) go to syslog only if a syslog daemon runs. None of it reaches Loki.
- **Do:** check on one node which files exist and whether `syslogd` writes `/var/log/messages`. Then add those paths to the Alloy config (a `local.file_match` on the node's `/var/log`, which Alloy already mounts) with a `job="k0s-node"` label.
- **Done when:** kubelet, k0s and kernel lines from every node are searchable in Loki.

### 18e. Proxmox host and PBS logs to Loki (host; new 2026-12-13)

- **State (2026-12-13):** no Proxmox host or PBS logs reach Loki, and Prometheus has no PBS metrics. On 2026-12-12 a host OOM killed two VMs on office-pve-amd; the order of events had to be rebuilt from 30-second Prometheus samples because the kernel log, the VM start/stop tasks and the Ceph logs were only on the host. The same week a long read on a PBS datastore could only be guessed to be a verify job (see also item 6).
- **Do (host):** install Grafana Alloy on each Proxmox host and PBS server from Grafana's apt repository, with `loki.source.journal` (kernel, `pvedaemon`, `pve-ha-*`, `qmeventd`, Ceph units) and a file source for `/var/log/pve/tasks/` and `/var/log/proxmox-backup/tasks/`, pushing to the Loki NodePort (`:30080`) with `job="proxmox-host"` and a `host` label. Give the push endpoint a stable address first (same problem as 18a: one fixed node address loses logs when that node is down). Add a `pbs-exporter` scrape for verify, GC, prune and datastore usage.
- **Done when:** an OOM kill, a `qmstart` task and a PBS verify task on any host can be found in Loki, and PBS task status is in Prometheus.

## Parked by the owner

Don't start these without being asked.

- **SDR hardware variants beyond RTL-SDR:** wait until there is a real device to test. The approach is per-variant image tags from one Dockerfile plus a device-plugin entry.
- **Native arm64 runners for image builds:** build time is not a problem today.
- **Ceph cephx step 2:** see [`plans/ceph-cephx-aes256k-step2.md`](plans/ceph-cephx-aes256k-step2.md); waits for kernel 7.0 on every node.

## Plans

| Plan | State |
|---|---|
| [Secrets: OpenBao + External Secrets](plans/openbao-eso.md) | Next platform item. Three decisions needed before any work. |
| [One software archive on the NAS](plans/software-archive.md) | Started 2026-12-11: storage, mounts and inventory done; links next. |
| [Ceph cephx aes256k, step 2](plans/ceph-cephx-aes256k-step2.md) | Parked until every node runs kernel 7.0 (earliest about 2027-05). |
