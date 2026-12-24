# sdr-mcp-edge-sdr

MCP server that lets an AI client explore the radio bands (24-1766 MHz, receive only) with a dongle on
`radio-pi02`. The tools are described in
[images/sdr-mcp](https://github.com/hwinther/wsh-rtl-sdr/tree/main/images/sdr-mcp) in wsh-rtl-sdr, where
the workload also lives (`deploy/sdr-mcp/`); it ships in the signed artifact
`ghcr.io/hwinther/wsh-rtl-sdr/manifests`, applied by [`wsh-rtl-sdr-manifests.yaml`](wsh-rtl-sdr-manifests.yaml).

It has its own dongle, `sdr.wsh.no/rtlsdr-explore` from
[sdr-device-plugin-edge-sdr](../sdr-device-plugin-edge-sdr/), so the AIS and ADS-B decoders on
`radio-pi01` are not affected. In away mode `radio-pi02` is off, and so is this.

## Setup (once)

```bash
kubectl --context EdgeSDR label node radio-pi02 edge-sdr/explore-antenna=true --overwrite

# The token MCP clients send. Keep a copy in the password manager.
kubectl --context EdgeSDR -n sdr-mcp-edge-sdr create secret generic sdr-mcp-secret \
  --from-literal=SDR_MCP_TOKEN="$(openssl rand -hex 32)"
```

`radio-pi02` also needs containerd's `device_ownership_from_security_context`
([raspberry-pi-worker.md](../../../../infra/k0s/raspberry-pi-worker.md) § SDR dongles).

| Secret key | Purpose |
| --- | --- |
| `SDR_MCP_TOKEN` | **Required**, at least 32 characters. Restart the Deployment after changing it. |

## Client

With `SDR_MCP_TOKEN` in the environment of Claude Code:

```bash
claude mcp add-json --scope user sdr \
  '{"type":"http","url":"https://sdr-mcp.mgmt-edge-sdr.wsh.no/mcp","headers":{"Authorization":"Bearer ${SDR_MCP_TOKEN}"}}'
```

## Troubleshooting

- Pod `Pending` with `Insufficient sdr.wsh.no/rtlsdr-explore`: the device plugin does not see the dongle
  (unplugged, or another serial).
- `sdr_status` says it could not open the dongle after a USB reset: delete the pod, so that it is
  allocated the new device node.
