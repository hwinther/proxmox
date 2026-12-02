---
name: k0s-node-maintenance
description: Procedures for k0s cluster node work, covering host or node reboots, rebalancing pods afterwards, k0s Autopilot version upgrades, drains with CNPG/RabbitMQ/ceph-rbd, node VM changes (CPU type, migration between Proxmox hosts), k0s-managed charts and node sysctl/kernel issues. Use when planning or doing a reboot, upgrade, drain, VM move or node fix on the production or edge-sdr k0s clusters, or after one when the cluster looks unbalanced.
---

# k0s node maintenance

**Production:**
- controllers prod01–03, workers prod04–05;
- Alpine, OpenRC (`k0scontroller`/`k0sworker`), logs in `/var/log/k0s.log` (timestamps in local time, UTC+1);
- restart k0s with stop, wait, start, not `rc-service ... restart`: `rc-service k0scontroller stop; while ps -o args | grep -q "[k]0s controller"; do sleep 2; done; rc-service k0scontroller start`. `restart` can start the new process while the old one is still stopping. The new one then exits with "another k0s process is still running" and the node stays down (prod02, 2026-12-02);
- controllers run with `--profile=controller` (2.5 GiB memory reservation for the control plane, `infra/k0s/production/k0s.yaml`). Only the controller leader writes a worker-profile ConfigMap from its static `/etc/k0s/k0s.yaml`, so profile changes need the file on all three plus a restart of each.

**edge-sdr:**
- controller edge01, plus the arm64 Pis radio-pi01 and radio-pi02 (Debian trixie).

The versioned controller config is `infra/k0s/production/k0s.yaml`. Runbooks:
- `infra/k0s/autopilot/README.md`
- `infra/k0s/return-from-shutdown.md`
- `infra/k0s/away-mode.md`
- `infra/k0s/node-onboarding.md`

**Read the relevant runbook first** and correct it when reality differs.

Host-side commands (SSH, sysfs, sysctl, `helm install`, `qm`) are usually blocked for Claude. Prepare the exact commands and let the user run them.

## Node sizes (allocatable)

| node | cores | memory | role |
|---|---|---|---|
| prod01 | 8 | 8 GiB | most CPU, but little free memory: check `node_memory_MemAvailable_bytes` before sending it large pods. Running out of memory freezes the whole controller (see the alert-triage row) |
| prod02 | 2 | 8 GiB | keep light |
| prod03 | 6 | 16 GiB | `node.wsh.no/gameserver=true` |
| prod04 | 3 | 16 GiB | gameserver label |
| prod05 | 2 | 8 GiB | `topology.wsh.no/colocated-with=truenas`; NAS-adjacent workloads prefer it |

Sizes as of 2026-12-02. Each production node VM is on its own Proxmox host; check with the `proxmox_vm_maxmem_bytes` query below.

The two 2-core nodes should not run much. The game servers on prod03/04 and the NAS-colocated stack on prod05 are intentional.

Node names in commands are exact: `kubectl get nodes` shows some as FQDN (`k0s-prod01.k0s.wsh.no`) and some as short names (`k0s-prod03`). Placement facts in older notes (which app or which VM sits where) go stale; check the live state.

## Rebooting a Proxmox host (not just one node)

A host reboot takes down **every guest on that host**. Find them first, because node VMs move between hosts:

```
kubectl get --raw "/api/v1/namespaces/observability-production/services/http:obs-kps-kube-prometheus-st-prometheus:9090/proxy/api/v1/query?query=proxmox_vm_maxmem_bytes"
```

Each result has the guest `name` and its host in `node`. The same read-only path answers other host questions (Ceph daemons, kernels, failed units) without SSH.

Then plan for all of it:
- **Several k0s nodes on one host:** add up the requests of all of them (step 1 below), and **cordon all of them before draining any**, so pods evicted from one don't land on the other.
- **A controller on the host:** etcd runs on 2 of 3 while it is down. Don't touch the other controller hosts in the same window.
- **Ceph OSD or mon on the host:** the user checks `ceph -s` and the pool `min_size` first, sets `ceph osd set noout` before the reboot, and unsets it when all PGs are active+clean again.
- **Other guests** (CI runner, network controller, test VMs) go down too; tell the user which.
- **Check the hosts that will receive the pods, not only the k0s requests.** On 2026-11-20 draining office-pve-i9 (prod03 + prod04) fit on paper, but most pods landed on prod01, whose host office-pve-amd also runs a 31 GB desktop VM and had about 2 GB free. prod01 went NotReady for minutes (load 35, API timeouts) and CNPG failed postgres-prod over by itself. Before draining two nodes at once: check host free memory (`node_memory_MemAvailable_bytes{instance="<host>"}`), cordon a node whose host is tight so nothing lands there, and park game servers first. Pods that end up Pending for lack of CPU are better than a frozen controller.
- **Watch the 2-core nodes after a drain.** prod02 took Prometheus, Grafana and all three CNPG primaries and its traefik failed liveness. Rebalance as soon as the drained nodes are back (cordon the full nodes, `rollout restart` their Deployments, uncordon).
- **If capacity is short,** the game servers are the cheapest thing to park. Their replica counts live in git (private-apps), so ask the user how they want it done; a live `kubectl scale` is reverted by Flux.
- After a shuttle02 reboot, guests that keep data on the TrueNAS VM can start before it is ready (apt-cacher-ng then answers 503 "Cannot allocate memory"); `pct reboot` them once TrueNAS is up.
- After boot the user checks: VMs started, `systemctl --failed` (the `zfs-volume-wait` race), NIC offloads still off on a host with an r8169 NIC, Ceph healthy.
- Then uncordon and rebalance (below).

## Before any reboot, drain or upgrade

1. Check what moves: `kubectl describe nodes | grep -A5 'Allocated resources'`. If the remaining nodes can't fit the drained node's requests, the drain hangs or pods pend.
2. **CNPG:** primaries have PDBs (minAvailable 1).
   - Cordon the node early and CNPG usually switches over by itself. Watch with `kubectl get clusters.postgresql.cnpg.io -A -w`.
   - If not: `kubectl -n <ns> patch cluster <name> --subresource=status --type=merge -p '{"status":{"targetPrimary":"<replica pod>"}}'`. The `kubectl cnpg` plugin is not installed.
   - Don't drain until every cluster is healthy on its new primary. There is no WAL archive, so an unplanned failover can wedge in `pg_rewind`.
   - Make sure the replica is **not** on the next node to be drained.
   - **A cordon alone can trigger a switchover.** Cordoning a node only to keep pods off it during someone else's drain moved a test cluster's primary away from it (2026-12-01). Expect that, or don't cordon a node that holds primaries.
3. **RabbitMQ:** it has a PDB with maxUnavailable 1 and only *preferred* anti-affinity, so check that two members don't end up on the nodes you drain.
   - **Ready is not enough.** Before a drain, and before and after planned network work (such as moving the router VM), run `rabbitmq-diagnostics metadata_store_status` on every member (the user runs it). Each must list all three members, with one leader. `[]` means its metadata store has stopped: fix that first (`RabbitmqMetadataStoreDown` in homelab-alert-triage).
   - Without quorum, a deleted or evicted member can hang in its preStop hook for up to 7 days.
4. **Hibernated games:** expect no backups; that's fine.
5. **Shutdown of everything:** `flux suspend kustomization postgres-cnpg-production` **before** annotating CNPG hibernation, because Flux strips the annotation. Follow `return-from-shutdown.md`.
6. Take a k0s backup on the leader before an upgrade.
7. **When the other nodes are nearly full, drain in stages.** `kubectl drain --pod-selector '<label> notin (...)'` moves the small pods first; then move the large ones (game servers, RabbitMQ members, storage) one at a time and check where each lands. Keep cordons short: backup pods pinned to a cordoned node pend, and a Job with `activeDeadlineSeconds` fails.

## Autopilot upgrades (k0s version)

- Plans are committed under `infra/k0s/autopilot/` (Flux doesn't watch that path) and applied by hand. Each is a one-shot singleton named `autopilot`.
- Verify the binary sha256 against the release `sha256sums.txt`. Do edge-sdr first as the trial, then production.
- Autopilot **drains every node** and **doesn't follow the list order**. Prepare **all** nodes before applying, for example the containerd v3-format drop-ins on the Pis for k0s ≥ 1.36.
- `kubectl get controlnodes` should list exactly the live controllers. A stale entry makes the Plan wait forever.
- The kubeconfig server (prod01) disappears while prod01 restarts. Use `--server https://<another controller>:6443` in watch loops.
- Expected noise during and after the upgrade:
  - Ready=Unknown for about a minute per node;
  - konnectivity re-pulling images on the Pis;
  - the kyverno-policies dry-run failing until admission is back;
  - Error pods left from evictions.
- After the upgrade:
  - check for **stale rbd mappings**: RWO pods stuck "still being used" (fix in homelab-alert-triage);
  - **rebalance** (below);
  - check that Flux supports the new Kubernetes minor version, and the reverse.

## Rebalance after reboots (always do it)

Kubernetes never moves running pods, so the last node back stays empty while others hit 90%+ requests. The backup pods, pinned to their app's node, then pend and backups stop silently.

1. Find nodes over about 90% CPU or memory requests.
2. Move **Deployment** pods: `kubectl rollout restart` (surge, no downtime). Delete StatefulSet pods only where a brief restart is fine.
3. To steer placement, cordon the full nodes around the restart, then uncordon. Default scoring sends pods to the emptiest node.
4. If prod05 came back empty, delete the NAS-colocated pods so they return to it by preference.
5. **Never move CNPG instance pods** for balancing. For RabbitMQ, move the operator, not the members.
6. Watch memory when moving game pods: their affinity is only preferred, so a large one can land on a node without the memory for it. A chart upgrade that recreates a StatefulSet pod (Loki, Alertmanager) can move it the same way. A controller with too little memory freezes, API included (prod01, 2026-12-02).
7. Afterwards, Pending backup Jobs schedule by themselves. Check with `kubectl get jobs -A | grep -v Complete`.
8. **Backup pods still Pending with "Insufficient cpu"** means their app's node is full of requests. Restart a few Deployments with large CPU requests and small memory use (operators, controllers) so they move to a node with room. On 2026-12-02 seven backups had pended for 12–14 hours on prod05 and prod02, and moving three 100–300m controllers cleared them.

## Node VM changes (Proxmox)

- **CPU type:** every k0s node needs AVX2 (`x86-64-v3` or `host`), because ceph-csi ≥ 3.18 and RHEL10-based images fail with "CPU does not support x86-64-v3". The change needs a stop and start.
- Never give a VM all of the host's threads, and use 1 socket × N cores.
- **Migrating a VM with a local ZFS disk** is offline, and the target needs the same storage ID.
  - A thick zvol on a nearly full pool fails the snapshot. Set `refreservation=none` on the source, then `auto` on the target.
  - Start the migration from the PVE task or API, not an SSH session that may drop.
  - **Cloud-init snippets are not migrated.** The node VMs use `cicustom` files on `local:snippets`. Copy every file named in `qm config <id> | grep cicustom` to the same path on the target before starting, or the start fails with `volume 'local:snippets/...' does not exist`.
  - **Limit the bandwidth when the target has one 1 Gbit NIC shared with the router** (shuttle01): `qm migrate <id> <target> --bwlimit <KiB/s>`. Check the task log for the real rate; the 2026-12-02 move of prod04 ran at the full ~111 MiB/s.
- Avoid Realtek r8169 NICs for node hosts (VXLAN offload bug). If one must be used, disable offloads and persist that.

## k0s-managed charts and extensions

- **Removing a chart from k0s.yaml runs helm uninstall, even with the finalizer stripped.** That took production's CNI down once.
- Cilium is now a Flux HelmRelease. For any other k0s-managed chart, plan removal as a short outage: have the exact version and a backup of the values ready for an immediate `helm install`, run by the user.
- Editing controller k0s config: edit all controllers, then restart them **one at a time**, waiting for each to be Ready and for `kubectl get controlnodes` to be stable before the next. Restart the leader last if you can tell which it is: the holder of `kube-node-lease/k0s-endpoint-reconciler` is a hashed ID, not a node name, so ask the user to check the k0s log on the controllers when it matters.

## Node OS issues

- `apk upgrade` replaces the running kernel's modules, so modules that weren't loaded (nfsv4) can't load until reboot. Reboot after kernel upgrades.
- inotify limits: nodes provisioned before the cloud-init fix need `/etc/sysctl.d/90-inotify.conf` (8192 / 524288).
- After host reboots, check Proxmox-side units such as `zfs-volume-wait`.
- Edge "away" parking sets `nodeSelector away=true` on edge DaemonSets and Deployments. **Flux does not remove it.** Patch out only that key, and check `get ds -A` for DESIRED 0.

## Finish

Report what was done per node and confirm each of these:
- all nodes Ready and uncordoned;
- Kustomizations and HelmReleases Ready;
- no Pending or ContainerCreating pods with RWO PVCs;
- CNPG clusters healthy (`kubectl get clusters.postgresql.cnpg.io -A`);
- request balance roughly even;
- backup Jobs completing.
