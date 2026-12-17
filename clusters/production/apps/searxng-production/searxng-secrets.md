# SearXNG secrets

Secret `searxng` in `searxng-production`, created by hand (not in git):

| Key | Used for |
|---|---|
| `SEARXNG_SECRET` | `server.secret_key`: signs SearXNG's tokens. Random. |
| `OPEN_METRICS_PASSWORD` | `general.open_metrics`: the password for `/metrics`, also used by the PodMonitor. Letters and digits only: it is written into settings.yml. |
| `METRICS_USERNAME` | The PodMonitor's Basic auth user name. SearXNG ignores it; any value. |

```bash
kubectl -n searxng-production create secret generic searxng \
  --from-literal=SEARXNG_SECRET="$(openssl rand -hex 32)" \
  --from-literal=OPEN_METRICS_PASSWORD="$(openssl rand -hex 24)" \
  --from-literal=METRICS_USERNAME=prometheus
```

The pod does not start without it (the init container and the container both read it). After
changing a value, restart the pod: `kubectl -n searxng-production rollout restart deploy/searxng`.
