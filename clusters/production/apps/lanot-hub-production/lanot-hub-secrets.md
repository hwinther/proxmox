# lanot-hub secrets & prerequisites

`lanot-hub` is the web UI for the lanot devices, on `https://iot.mgmt.wsh.no`. It has no login of its
own, so Authelia is the only gate. The contract with the app is `src/hub/deploy/README.md` in
hwinther/lanot.

## 1. `lanot-hub-config` Secret (create out-of-band)

One key, `config.json`, with the devices and the ranges to scan. The addresses are private and this
repo is public: never put the real file here.

```json
{
  "devices": [
    { "id": "greenhouse", "name": "Greenhouse", "address": "192.0.2.10" }
  ],
  "discovery": {
    "enabled": true,
    "ranges": ["192.0.2.0/24"],
    "stateFile": "/var/lib/lanot-hub/state.json"
  }
}
```

The addresses above are documentation examples, and the hub refuses them. `stateFile` must be under
`/var/lib/lanot-hub`. Leave out `listen`, `ui` and `allowedHosts`; an unknown field stops the hub at
startup.

```bash
kubectl -n lanot-hub-production create secret generic lanot-hub-config \
  --from-file=config.json=<path-to-config.json>
```

The hub reads the file only at startup. After a change:

```bash
kubectl -n lanot-hub-production create secret generic lanot-hub-config \
  --from-file=config.json=<path-to-config.json> --dry-run=client -o yaml | kubectl apply -f -
kubectl -n lanot-hub-production rollout restart deployment/lanot-hub
```

## 2. LDAP group `lanot-hub-users` (external slapd)

Authelia lets only members of `lanot-hub-users` in, with two factors, and denies everyone else (rules
in [`../authelia-production/authelia-helmrelease.yaml`](../authelia-production/authelia-helmrelease.yaml)).
Create it like `romslig-users`, see [`../romslig/romslig-secrets.md`](../romslig/romslig-secrets.md).

## 3. Packages

`ghcr.io/hwinther/lanot/hub` and `ghcr.io/hwinther/lanot/manifests` must both be public: there is no
pull credential here.

## 4. Network

The nodes must have a route to the device network, and the router must let TCP 8080 and UDP 9195
through from them. The network policy only allows the traffic.
