# Gateway API CRDs (both clusters)

`standard-install.yaml` is the upstream **standard channel** bundle, **v1.7.0**, unmodified:
`https://github.com/kubernetes-sigs/gateway-api/releases/download/v1.7.0/standard-install.yaml`.
It contains the CRDs (GatewayClass, Gateway, HTTPRoute, GRPCRoute, ReferenceGrant, ...) and the
upstream `safe-upgrades` ValidatingAdmissionPolicy. That policy stops experimental-channel CRDs from
being installed over these ones.

Version: Traefik v3.8 requires Gateway API standard v1.7.0 (Traefik v3 migration guide, "v3.8.0"). In v1.7.0 TCPRoute is `v1` in the standard channel; `v1alpha2` manifests are rejected (there are none here).
Pick the version Traefik documents for the running release. Don't pick the newest upstream release.
Leave the Traefik provider's `experimentalChannel` off: turning it on without the experimental CRDs
stops the Gateway provider from serving anything. HTTPRoute is standard.

Cilium also implements Gateway API, but `gatewayAPI.enabled` is not set in
`clusters/production/apps/cilium/helmrelease.yaml` (edge-sdr has no Cilium). Keep it that way so only Traefik reconciles Gateways.

Bump (together with a Traefik bump that documents the new version):

```bash
curl -sSLo bases/gateway-api/standard-install.yaml \
  https://github.com/kubernetes-sigs/gateway-api/releases/download/<version>/standard-install.yaml
```

Used by `clusters/production/apps/gateway-api` and `clusters/edge-sdr/apps/gateway-api`. The platform
Gateway is `traefik/traefik` in `../traefik-gateway/gateway.yaml`.
