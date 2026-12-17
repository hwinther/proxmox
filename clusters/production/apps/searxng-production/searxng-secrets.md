# SearXNG secrets

Secret `searxng` in `searxng-production`, created by hand (not in git):

| Key | Used for |
|---|---|
| `SEARXNG_SECRET` | `server.secret_key`: signs SearXNG's tokens. Random. |
| `OPEN_METRICS_PASSWORD` | `general.open_metrics`: the password for `/metrics`, also used by the PodMonitor. Letters and digits only: it is written into settings.yml. |
| `METRICS_USERNAME` | The PodMonitor's Basic auth user name. SearXNG ignores it; any value. |
| `BRAVE_API_KEY` | Optional. Brave Search API key for the `braveapi` engine; without it the engine is left out. |

```bash
kubectl -n searxng-production create secret generic searxng \
  --from-literal=SEARXNG_SECRET="$(openssl rand -hex 32)" \
  --from-literal=OPEN_METRICS_PASSWORD="$(openssl rand -hex 24)" \
  --from-literal=METRICS_USERNAME=prometheus
```

### Brave Search API key

Create the key at <https://api-dashboard.search.brave.com>. Every plan gets $5 of credit a month
(about 1,000 requests). So the engine stops when the credit is gone instead of charging the card,
set the dashboard's monthly usage limit to $0 and turn off auto-reload, then check the first month's
invoice. Add the key to the existing Secret:

```bash
kubectl -n searxng-production patch secret searxng --type merge \
  -p "{\"stringData\":{\"BRAVE_API_KEY\":\"<key>\"}}"
kubectl -n searxng-production rollout restart deploy/searxng
```

The pod does not start without it (the init container and the container both read it). After
changing a value, restart the pod: `kubectl -n searxng-production rollout restart deploy/searxng`.
