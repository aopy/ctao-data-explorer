==============
Download flows
==============

These sequences complement the :doc:`architecture` overview. They show the normal
login and download paths, including the credentials passed between components.
**SID** is the session cookie identifier, **UAT** the user access token, **SAT** a
storage access token, and **RT** a refresh token. Auth Service includes the request
relay functionality.

Single-file browser download
----------------------------

The user signs in, searches for observations and selects a file. The Portal
prepares a storage URL and a separate bearer token; the browser downloads the file
directly from dCache.

.. figure:: ../diagrams/single-file-browser-download.svg
   :alt: OIDC login, server-side session creation, public metadata search, IAM token exchange and direct browser download from dCache.
   :width: 100%

   Single-file browser download, from login to saving the file.

:download:`Open the SVG <../diagrams/single-file-browser-download.svg>` |
:download:`Download the Mermaid source <../diagrams/single-file-browser-download.mmd>`

Bulk download via manifest and package
--------------------------------------

The Basket interface creates an immutable download and exports a credential-free
manifest. The generated-script endpoint has been removed. See :doc:`bulk-download`
for the manifest format, deployment settings and security boundaries.

1. The browser sends ``POST /auth/downloads`` with the basket ID, session cookie
   and CSRF token. The services check ownership, resolve catalogue references and
   freeze the selected files.
2. The browser saves the manifest from ``GET /auth/downloads/{id}/manifest``.
   Its URLs use ``/v1/downloads/{id}/files/{file_id}``.
3. The installed ``sdc-download`` package authenticates independently through IAM
   device authorization, or refreshes its saved login. No browser cookie is copied.
4. Each file request sends the user access token to the gateway. The services
   check ownership and collection permissions, then return a short-lived dCache
   redirect using a collection-scoped storage token.
5. The package strips the gateway bearer on the first redirect, follows HTTPS
   storage redirects and saves the data and a credential-free report.

The manifest alone grants no access. Access tokens remain in CLI memory; the
refresh credential is stored locally with owner-only permissions. The transient
storage redirect must not be logged. File bytes travel directly from dCache to
the user's machine.

Diagram maintenance
-------------------

Editable Mermaid sources and SVG assets are stored together in ``docs/diagrams``.
Sphinx includes the SVGs directly, so building the documentation requires no Mermaid
extension or browser-based diagram rendering. When a flow changes, update the
``.mmd`` source and the corresponding SVG together; see ``docs/diagrams/README.md``.
