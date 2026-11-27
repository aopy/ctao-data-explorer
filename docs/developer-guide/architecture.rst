============
Architecture
============

The React frontend uses a Portal backend for authentication, observation searches,
basket management and download preparation. Data files are transferred directly
from the intermediate DL3 storage system to the user's browser or installed download package.

Component overview
------------------

.. figure:: ../diagrams/general-architecture.svg
   :alt: User device, Portal backend, CTAO IAM, metadata services and dCache storage, with their principal connections.
   :width: 100%

   Logical components and service groups. Redis session and query-cache roles are
   shown separately; this does not imply separate deployed Redis servers.

:download:`Open the SVG <../diagrams/general-architecture.svg>` |
:download:`Download the Mermaid source <../diagrams/general-architecture.mmd>`

Components and responsibilities
-------------------------------

- **Frontend**: React (CRA), Axios, Bootstrap and map/chart widgets. It displays
  search results and baskets, and saves downloaded files or token-free manifests.
- **Auth Service**: handles OpenID Connect login with CTAO IAM, server-side
  sessions and authenticated request forwarding. The relay is functionality of
  this service. It also authenticates CLI bearer tokens at the download gateway.
- **FastAPI backend**: provides public search and the authenticated basket API.
  PostgreSQL holds Portal application records, including users and baskets. Redis
  provides session storage and query caching.
- **Download Service**: maps file references to allowed HTTPS storage URLs and
  exchanges user tokens for temporary storage tokens. It returns file descriptors
  for the legacy single-file flow. For bulk downloads it stores immutable snapshots,
  exports token-free manifests, checks each file start and returns a short-lived
  redirect to storage. Shared Redis holds snapshots and encrypted token caches.
- **Metadata services**: the TAP Server exposes an ObsCore table queried through
  TAP/ADQL. The Metadata DB supplies observation metadata for ObsCore ingestion.
  It is distinct from the Portal's PostgreSQL application database. The ingestion
  connection in the diagram is a logical view, not a deployment specification.
- **Intermediate DL3 storage**: a dCache system with an HTTPS door and data pools.
  Clients download directly from storage; the door may redirect them to a pool.

Authentication and download boundaries
--------------------------------------

The browser holds an opaque session identifier in the HttpOnly session cookie.
The Auth Service looks up the associated user access token in Redis and forwards
it to backend services when needed. User refresh tokens are encrypted in session
storage; client secrets remain on the server.

Public searches do not require a user bearer token. Private basket requests go
through the Auth Service; the backend checks identity and ownership and validates
XSRF cookie/header pairs on basket mutations.

The API accepts bearer credentials independently of a BFF session cookie. It
checks the JWT signature, issuer, required expiry and nonempty subject, plus
audience when ``OIDC_AUDIENCE`` is configured. Basket and history ownership uses
the verified IAM ``sub``, rather than email or the browser session identifier.
Existing mutation CSRF checks remain in place during the external BFF migration.

Single-file download preparation (``/api/v1/signed-urls``) checks bearer header
syntax and delegates token acceptance to IAM token exchange; IAM denial returns
HTTP 403 without issuing storage credentials. Its status endpoint
(``/api/v1/signed-urls/{request_id}``) currently checks bearer syntax only and
returns request metadata without tokens. Independent token validation and
subject-based authorization for that endpoint remain a production hardening gap.
The separate bulk-download snapshot API validates bearer identity and snapshot
ownership.

Downloads use a separate storage bearer token obtained through IAM token exchange.
The legacy single-file browser flow receives it with the storage URL. The bulk
package authenticates independently using device authorization, retains a refresh
credential locally, and requests each frozen file through the gateway. It removes
its gateway bearer on the first redirect; file bytes then come directly from
storage. The manifest contains no credentials. The diagrams on this page predate
that package flow; :doc:`bulk-download` defines the authenticated manifest download implementation.

See :doc:`download-flows` for login, cookie, token and data-transfer sequences,
:doc:`bulk-download` for user instructions, and :doc:`standards` for the supported
interoperability standards. Job Preview submission is outside this overview.
