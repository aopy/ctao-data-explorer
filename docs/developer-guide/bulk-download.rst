=========================
Bulk download from Basket
=========================

Bulk downloads use the separately installed ``ctao-sdc-download`` Python package
and a credential-free manifest. This is the only supported Basket download flow;
the generated-script endpoint and runtime have been removed. Single-file browser
downloads continue to use the existing signed-URL endpoint.

User workflow
-------------

1. Sign in, choose a basket and click **Create download**.
2. Review included and unavailable files, then click **Save manifest**.
3. Install the package (Python 3.12+, Linux/macOS; Windows via WSL) and run::

       pip install ctao-sdc-download
       sdc-download ctao-download-DOWNLOAD_ID.ndjson --output-dir ./ctao-data

Until the new package release is published, install the sibling checkout with
``pip install -e ../sdc-download`` instead.

The package asks the user to approve the portal hostname and, on first login,
complete IAM's device authorization in a browser. It uses five concurrent
transfers by default; ``--jobs 1`` is sequential. Rerunning resumes safe partial
files and skips verified completed files. Reports record UTC execution times,
the manifest name, package version and per-file outcomes, without credentials.

Exact catalogue byte lengths and checksums are verified when present. Missing
checksums are explicitly reported; estimated ObsCore sizes are not treated as
exact lengths. Existing unverified files are not overwritten. The package's
``getting-started.rst`` documents format support, authentication and resume rules.

Authenticated manifest download architecture
--------------------------------------------

``POST /auth/downloads`` accepts ``{"basket_id": 42}``. The auth service checks
the browser session and CSRF token and forwards the server-held IAM access token.
The Download Service checks identity, asks the backend for the owned basket's
observations, and re-queries the operator-configured TAP catalogue. Browser-saved
LFNs and URLs are never trusted. It resolves references into configured
collections, deduplicates storage identities, and stores an immutable snapshot.

Each creation receives a new download ID linked to the basket. Editing or
deleting the basket does not edit or revoke existing snapshots. File IDs are
stable within their snapshot. Redis expires snapshots after the configured idle
time (default 24 hours); authenticated owner access renews that idle time.
There is no fixed number-of-files cap.

``GET /auth/downloads/{id}/manifest?format=ndjson`` returns the token-free
manifest. ``format=metalink`` and ``format=urls`` are also available. Entries use
``https://PORTAL/v1/downloads/{id}/files/{file_id}``; no storage paths or
credentials are embedded. A manifest alone does not grant access to its files.

Manifest example
~~~~~~~~~~~~~~~~

An NDJSON export contains one JSON object per file, with the same fields used by
the ``sdc-download`` documentation:

.. code-block:: json

    {"url": "https://portal.example/v1/downloads/280e9c96870f41a4b1ac573f815fbace/files/1", "filename": "dl3-event-obs5000000001.fits.gz", "size": null, "checksum": null}
    {"url": "https://portal.example/v1/downloads/280e9c96870f41a4b1ac573f815fbace/files/2", "filename": "dl3-event-obs5000000002.fits.gz", "size": null, "checksum": null}

The hostname and download ID above are illustrative; export a fresh manifest for
actual use. ``size`` is the exact byte length when known, otherwise ``null``.
``checksum`` is ``null`` when unavailable, or an object containing ``algorithm``
and its hexadecimal ``value``. URLs point to the gateway, not directly to dCache:
authenticated requests receive short-lived storage redirects at execution time.
No bearer or refresh tokens are included in the export.

The public route is ``/v1/downloads/{id}/files/{file_id}``; ingress forwards this
prefix to the auth service separately from the backend's ``/api`` routes.
Pre-release manifests containing ``/api/v1/downloads`` must be regenerated.

File authorization and storage redirects
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The public file route accepts a browser session or a CLI bearer token. Both the
gateway and Download Service validate signature, issuer, audience and expiry.
Each file start checks the owner, frozen membership, configured collection
permission against the presented token's group claims, and a shared per-user
rate limit. Permissions reflect the current access token's claims, not a live
IAM introspection on every request. Group changes take effect when fresh claims
are issued. Changed collection configuration invalidates old snapshot entries.

On a cache miss, the Download Service performs two token exchanges:

* User token to a delegated token for the Download Service, requesting
  ``openid wlcg.groups``.
* Delegated token to a short-lived token for the storage audience and exactly
  one configured ``storage.read:/collection/`` scope.

Granted scopes must exactly match the requested scopes. A storage token is
cached per issuer/user/collection/configuration in encrypted Redis storage,
with expiry before its IAM lifetime. Concurrent starts share the cached token;
IAM requests are bounded by ``DOWNLOAD_TOKEN_EXCHANGE_CONCURRENCY`` per service
process. Cached tokens are not reused to bypass a failed permission check.

The response is a non-cacheable 302 to the dCache door with ``authz`` in the
query string. The package removes its gateway Authorization header on the first
redirect, even for the same host, and follows HTTPS-only storage redirects.
File bytes pass directly from dCache to the client. Resume and retry always
start again at the permanent gateway URL.

Security and operational boundaries
-----------------------------------

* Refresh credentials stay on the user's machine in owner-only files. They
  never appear in manifests, reports or portal downloads. The package can also
  use ``SDC_TOKEN`` or ``oidc-agent``; unattended use requires a trusted gateway
  explicitly configured through ``--gateway`` or ``SDC_GATEWAY``.
* The transient storage token still exists in redirect URLs and client memory.
  It grants read access to a whole configured collection until expiry, not just
  one file. Do not log redirect Location values, Authorization headers or
  ``authz`` query parameters at the gateway, tracing layer, door or pool.
* New endpoint responses use ``Cache-Control: no-store`` and redirects also use
  ``Referrer-Policy: no-referrer``. File-start audit events contain download/file
  IDs and a hashed user identifier, without tokens or storage URLs.
* Creation and file-start rates are shared across service replicas using Redis.
  These are admission limits, not active-transfer counts: the server does not
  observe completion of direct storage transfers. Dynamic multi-user concurrency
  remains future work.
* Pre-add basket permission checks, proposal-specific policy/OPA and unattended
  creation from arbitrary observation lists are deferred. Collection rules must
  be configured explicitly; there is no implicit public collection.

Deployment
----------

Deploy the backend, auth service, Download Service and frontend together. No SQL
migration is required. Snapshots and encrypted token caches require shared Redis;
use appropriate persistence, availability and access controls for the desired
snapshot lifetime. Keep service-to-service endpoints private to the cluster.

Configure the auth service::

    DOWNLOAD_PUBLIC_ORIGIN=https://portal.example
    DOWNLOAD_OIDC_AUDIENCE=https://portal.example
    OIDC_ISSUER=https://iam.example/
    OIDC_SCOPES=openid profile email offline_access wlcg.groups

The download relay target must end in ``/api/v1``, for example
``http://download:8002/api/v1``, for the existing single-file signed-URL relay.
The manifest gateway uses the same service origin with the absolute ``/v1/downloads``
path. Configure the backend's ``OIDC_AUDIENCE`` to accept
the same portal audience and configure its authoritative ``DEFAULT_TAP_URL`` and
``DEFAULT_OBSCORE_TABLE``. Use authenticated/trusted transport for catalogue and
internal service traffic. TAP must provide LFNs or direct storage URLs; estimated
sizes and unlabelled checksums cannot substitute for exact integrity metadata.

The Download Service requires ``IAM_TOKEN_ENDPOINT`` to use HTTPS and the same
host and port as ``DOWNLOAD_OIDC_ISSUER``. Token exchange never follows redirects;
request parameters cannot select an alternative identity endpoint.

Configure the Download Service::

    DOWNLOAD_PUBLIC_ORIGIN=https://portal.example
    DOWNLOAD_OIDC_ISSUER=https://iam.example/
    DOWNLOAD_OIDC_AUDIENCE=https://portal.example
    DOWNLOAD_CATALOGUE_BASE_URL=http://backend:8000
    DOWNLOAD_STORAGE_AUDIENCE=STORAGE_AUDIENCE_AGREED_WITH_IAM_AND_PIC
    DOWNLOAD_IDLE_SECONDS=86400
    DOWNLOAD_STORAGE_TOKEN_SECONDS=300
    DOWNLOAD_CREATES_PER_MINUTE=10
    DOWNLOAD_STARTS_PER_MINUTE=120
    DOWNLOAD_TOKEN_EXCHANGE_CONCURRENCY=10

Supply ``DOWNLOAD_REDIS_URL``, ``DOWNLOAD_CACHE_ENCRYPTION_KEY`` (a Fernet key),
``DOWNLOAD_SERVICE_CLIENT_ID`` and ``DOWNLOAD_SERVICE_CLIENT_SECRET`` using the
existing Kubernetes Secret, not committed values. Keep ``IAM_TOKEN_ENDPOINT``
configured as for the existing service. All replicas must share the Redis store
and encryption key. Key rotation discards unreadable cached tokens and causes
fresh exchanges.

An illustrative collection configuration (replace roots/groups with agreed
values, do not deploy this example blindly)::

    DOWNLOAD_COLLECTIONS_JSON={"open":{"lfn_prefix":"lfn:/data/","storage_prefix":"https://storage.example/CTAO/Open-SDC/data/","scope":"storage.read:/CTAO/Open-SDC/data/","groups":["/ctao/open"]}}

``public: true`` can explicitly designate a collection readable by any
authenticated owner. Otherwise at least one configured group must match
``wlcg.groups`` (or ``groups``). The storage scope must equal the configured path,
including its trailing slash. Existing legacy LFN/scope variables do not
configure download collections.

IAM administrators must register the public client ``sdc-download`` for device
and refresh grants, issue tokens with the portal audience and required group
claims, and permit the Download Service's two-step delegation and exact
collection scope. The browser client's access tokens must also include that
audience and the necessary claims. Use matching subject identifiers across the
browser and CLI clients (pairwise identifiers would prevent ownership matching).
Storage token lifetime must be 5–10 minutes
as configured; overlong or missing lifetime/scope responses are rejected.
Coordinate these policies and the storage audience with IAM/PIC before live use.

The Helm defaults and AIV paths route ``/v1/downloads`` and
``/.well-known/oauth-protected-resource`` to **auth**, ahead of the generic
``/api`` route to **backend**. Custom ingress path lists must include both routes.
Terminate public TLS at the ingress; local testing also needs a trusted HTTPS
origin. All manifest download requests fail closed if required configuration is absent.

Testing
-------

Install the sibling package into the test environment to enable the cross-project
contract test::

    pip install -e ../sdc-download
    python -m pytest -o addopts='' download_service/tests

The package has independent HTTPS integration tests, including redirect header
stripping, bounded concurrency, retries, resume, checksum verification and reports.
The portal tests cover immutable snapshots, authorization, exchange scopes,
metadata discovery, gateway forwarding and the catalogue lookup. The cross-project
test consumes a real service manifest through the installed CLI against local
HTTPS storage. IAM, TAP and the snapshot store are deterministic test doubles.

The Playwright test signs into the configured test deployment, searches
``SS_016``, creates a temporary basket, exports its manifest and executes the
installed package against the local HTTPS fixture. It requires the sdc-download
frontend, normal deployment test credentials and ``sdc-download`` installed in
the runner. Without the sibling package, cross-project tests explicitly skip;
CI should install the candidate wheel/checkout before running them. No test
here establishes production IAM policy compatibility or PIC throughput.

Troubleshooting a basket 401 after login
----------------------------------------

``OIDC_AUDIENCE`` (backend) and ``DOWNLOAD_OIDC_AUDIENCE`` (auth and download)
validate the audience that IAM must issue. The auth service also sends
``DOWNLOAD_OIDC_AUDIENCE`` as the ``audience`` parameter during authorization,
authorization-code exchange and refresh. Restart the auth service after changing
it, then log out and sign in again to obtain a new token. Existing session tokens
do not change when environment settings change.

A valid, unexpired token with IAM's default WLCG audience will still be rejected
if the services expect the portal audience. The frontend's generic 401 handler
currently calls this "session expired"; that message alone does not establish
that the cookie or session expired. Do not disable audience validation to fix
this mismatch. IAM must permit and issue the requested audience.

For local development, Caddy at ``https://localhost:8443`` with ``tls internal``
and a reverse proxy to the auth service provides the package's HTTPS gateway.
That minimal Caddyfile does not serve the frontend or the public backend API.
The existing browser development flow may continue on its configured HTTP
ports. Serving the entire portal through Caddy additionally requires routing the
frontend and API, same-origin frontend URLs, and a matching registered OIDC
callback. The package must trust Caddy's local CA, for example through
``--ca-file``; TLS verification must stay enabled.
