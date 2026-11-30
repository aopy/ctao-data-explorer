# CTAO Data Explorer Helm Chart

This Helm chart deploys the CTAO Data Explorer application on a Kubernetes cluster.

## Prerequisites

- Kubernetes 1.19+
- Helm 3.0+
- PV provisioner support in the underlying infrastructure (for PostgreSQL persistence)

## Components

This chart deploys the following components:

- **Backend**: FastAPI application (port 8000)
- **Frontend**: React/Node.js application (port 3000)
- **PostgreSQL**: Database server (port 5432)
- **Redis**: Cache server (port 6379)

## Installing the Chart

### Build Docker Images

Before installing, build the required Docker images:

```bash
# Build backend image
docker build -t ctao-data-explorer-backend:latest -f Dockerfile.backend .

# Build frontend image
docker build -t ctao-data-explorer-frontend:latest -f Dockerfile.frontend .
```

### Install the Chart

To install the chart with the release name `my-release`:

```bash
helm install my-release ./helm/ctao-data-explorer
```

### Install with Custom Values

Create a `custom-values.yaml` file with your configuration:

```yaml
backend:
  image:
    repository: your-registry.com/ctao-data-explorer-backend
    tag: "v1.0.0"

  env:
    POSTGRES_PASSWORD: "secure-password"

frontend:
  image:
    repository: your-registry.com/ctao-data-explorer-frontend
    tag: "v1.0.0"

ingress:
  enabled: true
  hosts:
    - host: data-explorer.yourdomain.com
      paths:
        - path: /api
          pathType: Prefix
          backend: backend
        - path: /
          pathType: Prefix
          backend: frontend
  tls:
    - secretName: data-explorer-tls
      hosts:
        - data-explorer.yourdomain.com

postgresql:
  primary:
    persistence:
      enabled: true
      size: 20Gi
      storageClass: "standard"
```

Then install with:

```bash
helm install my-release ./helm/ctao-data-explorer -f custom-values.yaml
```

## Upgrading the Chart

To upgrade an existing release:

```bash
helm upgrade my-release ./helm/ctao-data-explorer -f custom-values.yaml
```

## Uninstalling the Chart

To uninstall/delete the `my-release` deployment:

```bash
helm uninstall my-release
```

## Configuration

The following table lists the configurable parameters of the chart and their default values.

### Global Parameters

| Parameter | Description | Default |
|-----------|-------------|---------|
| `global.imagePullSecrets` | Global Docker registry secret names | `[]` |

### Backend Parameters

| Parameter | Description | Default |
|-----------|-------------|---------|
| `backend.enabled` | Enable backend deployment | `true` |
| `backend.replicaCount` | Number of backend replicas | `1` |
| `backend.image.repository` | Backend image repository | `ctao-data-explorer-backend` |
| `backend.image.tag` | Backend image tag | `latest` |
| `backend.image.pullPolicy` | Image pull policy | `IfNotPresent` |
| `backend.service.type` | Kubernetes service type | `ClusterIP` |
| `backend.service.port` | Service port | `8000` |
| `backend.resources.limits.cpu` | CPU limit | `1000m` |
| `backend.resources.limits.memory` | Memory limit | `1Gi` |
| `backend.autoscaling.enabled` | Enable HPA | `false` |
| `backend.env` | Environment variables | See values.yaml |

### Frontend Parameters

| Parameter | Description | Default |
|-----------|-------------|---------|
| `frontend.enabled` | Enable frontend deployment | `true` |
| `frontend.replicaCount` | Number of frontend replicas | `1` |
| `frontend.image.repository` | Frontend image repository | `ctao-data-explorer-frontend` |
| `frontend.image.tag` | Frontend image tag | `latest` |
| `frontend.service.type` | Kubernetes service type | `ClusterIP` |
| `frontend.service.port` | Service port | `3000` |

### PostgreSQL Parameters

| Parameter | Description | Default |
|-----------|-------------|---------|
| `postgresql.enabled` | Enable PostgreSQL | `true` |
| `postgresql.auth.username` | PostgreSQL username | `ao` |
| `postgresql.auth.password` | PostgreSQL password | `password` |
| `postgresql.auth.database` | PostgreSQL database name | `fastapi_db` |
| `postgresql.primary.persistence.enabled` | Enable persistence | `true` |
| `postgresql.primary.persistence.size` | PVC size | `8Gi` |

### Redis Parameters

| Parameter | Description | Default |
|-----------|-------------|---------|
| `redis.enabled` | Enable Redis | `true` |
| `redis.master.updateStrategy` | Redis Deployment update strategy | `{type: Recreate, rollingUpdate: null}` |
| `redis.master.persistence.enabled` | Enable persistence | `false` |

### Ingress Parameters

| Parameter | Description | Default |
|-----------|-------------|---------|
| `ingress.enabled` | Enable ingress | `false` |
| `ingress.className` | Ingress class name | `haproxy` |
| `ingress.hosts` | Ingress hosts configuration | See values.yaml |

## Accessing the Application

After installation, follow the instructions in the NOTES output to access your application.

### Port Forwarding (for testing)

```bash
# Access frontend
kubectl port-forward svc/my-release-ctao-data-explorer-frontend 3000:3000

# Access backend API
kubectl port-forward svc/my-release-ctao-data-explorer-backend 8000:8000
```

Then visit:
- Frontend: http://localhost:3000
- Backend API: http://localhost:8000

## Production Considerations

1. **Security**:
   - Change default passwords in `values.yaml`
   - Use Kubernetes secrets for sensitive data
   - Enable TLS/HTTPS with proper certificates

2. **Persistence**:
   - Enable PostgreSQL persistence for production
   - Configure appropriate storage classes
   - Set up regular database backups

3. **Scaling**:
   - Enable HPA for backend and frontend
   - Configure resource limits appropriately
   - Consider using Redis persistence if needed

4. **Monitoring**:
   - Integrate with Prometheus/Grafana
   - Set up logging aggregation
   - Configure alerting rules

## Troubleshooting

### Check pod status
```bash
kubectl get pods -l app.kubernetes.io/instance=my-release
```

### View logs
```bash
kubectl logs -l app.kubernetes.io/component=backend
kubectl logs -l app.kubernetes.io/component=frontend
```

### Debug backend connection
```bash
kubectl exec -it deployment/my-release-ctao-data-explorer-backend -- sh
```

## License

This project is licensed under the terms specified in the LICENSE file.

## Internal web-bff evaluation

Browser authentication continues to use `auth_service`. The opt-in `bff` Helm
subchart is pinned to `1.0.0-rc.1` from CTAO Harbor. It has no ingress;
`/api`, `/auth` and the frontend keep their existing destinations. No post-renderer
is needed: everything is set through values.

Create one Secret in the release namespace with your secret-management process.
It must contain `IAM_CLIENT_ID`, `IAM_CLIENT_SECRET`, `MASTER_HMAC_KEY`,
`ADMIN_API_KEY` and `REDIS_PASSWORD`. Earlier values used `bffIntegration.redisSecret`
with a `redis-password` key; move that password into `REDIS_PASSWORD` of this Secret. The HMAC and admin keys must be distinct,
stable values of at least 32 characters. Never put their contents in
command-line arguments.

Use a private values file (excluded from Git and chart packages):

```yaml
bff:
  enabled: true
  secrets:
    existingSecret: explorer-bff
  config:
    iamIssuerUri: https://iam.example.org
    allowedOrigins: https://explorer.example.org
    postLogoutRedirectUri: https://explorer.example.org/
  networkPolicy:
    kubeletCIDR: 10.20.0.0/16   # node CIDR of the cluster
```

Configure `bff.imagePullSecrets` separately when Harbor requires authentication;
parent image pull settings do not propagate. Do not enable the upstream ingress,
Redis or autoscaling. `nameOverride` is not supported while the BFF is enabled.

### Routes

The chart renders the routes file into the ConfigMap `bffIntegration.routesConfigMap`
(`explorer-bff-routes`) and mounts it at `/app/config` through `bff.extraVolumes`.
Helm cannot template subchart values, so the ConfigMap name appears in both
values and the render fails if they differ; override both to run several releases
in one namespace.

Every route has `RequireLogin=` and `TokenRelay=`; a route without
`RequireLogin=` would be open. Only the data access route has `ApiRateLimit=`
(100 requests per minute per user and pod by default), so per-file download
requests are not throttled. `/v1/dataaccess/**` maps to backend
`/api/**`. With download enabled, `/v1/downloads/**` maps unchanged to the
download service and `/v1/download/**` maps to `/api/v1/**`. The BFF checks the
CSRF token before relaying, and drops its session cookie and any browser
`Authorization` header.

The BFF reads the routes file and Secret only at start. After changing either,
run `kubectl -n <namespace> rollout restart deployment/<release>-bff`.

### Redis

By default a dedicated, password-protected Redis (`explorer-bff-redis`) stores the
sessions, isolated by NetworkPolicy from the API cache Redis and PostgreSQL.
Restarting it ends sessions and nothing else.

For production use a managed Redis over TLS:

```yaml
bffIntegration:
  bundledRedis: false
bff:
  config:
    redisHost: redis.example.org
    redisSsl: "true"
  networkPolicy:
    redisEgress:
      to:
        - ipBlock:
            cidr: 10.1.0.0/24
```

### Private IAM or Redis CA

web-bff documents no trust store setting. A JVM trust store can be supplied with
the generic upstream values; this is untested against a private CA:

```yaml
bff:
  extraVolumes:
    - name: routes
      configMap:
        name: explorer-bff-routes
    - name: ca
      secret:
        secretName: explorer-bff-truststore   # key truststore.p12, no password
  extraVolumeMounts:
    - name: routes
      mountPath: /app/config
      readOnly: true
    - name: ca
      mountPath: /etc/ca
      readOnly: true
  extraEnv:
    - name: JAVA_TOOL_OPTIONS
      value: -Djavax.net.ssl.trustStore=/etc/ca/truststore.p12 -Djavax.net.ssl.trustStoreType=PKCS12
```

The store replaces the JVM defaults, so include any public CAs that are also
needed. `SSL_CERT_FILE` has no effect on the JVM. Lists in values replace the
defaults, so repeat the `routes` volume and mount as shown.

### NetworkPolicy

The upstream policy is enabled. It admits ingress-nginx to port 8080 and the
kubelet to management port 8081 (`kubeletCIDR`), and allows egress to Redis, the
backend and download pods, DNS and public HTTPS. An IAM at a private address
needs `bff.networkPolicy.extraEgress`. If the ingress controller is not in the
namespace `ingress-nginx`, see the upstream README for `applicationFrom`. Never
route the management port, which serves the GDPR erasure endpoint, through an
ingress.

### IAM client registration

The BFF serves `/auth/**`, `/oauth2/**` and `/login/oauth2/**` itself. Register
in IAM, for the externally visible BFF base URL, the redirect URI
`<base>/login/oauth2/code/indigo-iam` and the post-logout URI set in
`bff.config.postLogoutRedirectUri`. Check that the IAM discovery document lists a
`revocation_endpoint`. Rate limits are counted per pod.

### Rollback

Keep the previous release and its private values. Roll back with `helm rollback`
or `bff.enabled=false`; `auth_service` stays active throughout this phase. Never
flush shared Redis or delete database or PVC data. Session Redis holds
disposable data only.

### Still to do before cutover

Live validation against IAM staging: anonymous request to a relayed route gets
401, login, relayed token reaches the backend, sessions survive two replicas and a
pod replacement. Decide `bff.config.loginAudiences` against the audience the API
and download service verify.

The upstream README on `main` documents `ALLOWED_HOSTS` (`config.allowedHosts`);
chart 1.0.0-rc.1 does not have that key, so set it after the next upstream release.
