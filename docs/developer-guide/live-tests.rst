Live integration tests
======================

Verify the deployed portal's actual integration with **Majestix IAM** and
**PIC dCache storage**: log in, browse all available observations, download a real file,
and verify its integrity. The suite also checks logout, unauthenticated rejection,
SIMBAD and NED resolution, and real Aladin, font CSS, and survey imagery loading.
This repository defines the tests; the **Flux repository will execute the
scheduled job** against the existing staging deployment.

The ``prod`` marker selects scenarios suitable for production, preproduction,
staging, and CI. ``--live`` requires all seven live scenarios against
``FRONTEND_URL``, including the variants marked ``external``. It disables browser
request capture and interception, uses real storage, and verifies TLS certificates.
Routine CI excludes ``external`` and uses the existing local fixtures.

Set up the job in Flux
----------------------

1. Use ``harbor.cta-observatory.org/common/aiv-playwright:v5.6.0`` and retrieve a
   pinned checkout of this repository; the image does not contain these tests.
   Run as UID 1000 with a writable home directory, as in the existing Helm test
   pod. Run the command below from the ``ctao-data-explorer`` checkout.
2. Set ``FRONTEND_URL`` to the staging portal URL. Store a dedicated IAM user
   account in protected/masked ``TEST_USER`` and ``TEST_PASSWORD`` CI variables. It must
   support unattended login/consent and have read access to the selected file.
   Set ``LIVE_IAM_ISSUER`` for the target IAM; it defaults to Majestix.
3. Copy :download:`the fixture template <../../tests/live-download.example.json>`, confirm
   its storage mapping, and fill in independently confirmed byte size and
   SHA-256. Supply it as a CI file variable named ``LIVE_DOWNLOAD_FIXTURE``.
4. Ensure runner connectivity to the SDC Portal, IAM instance, PIC, SIMBAD, NED,
   Aladin and its survey hosts, and Google Fonts. Provide trusted TLS certificates
   and dCache CORS permitting the portal's bearer requests. The catalogue must
   contain observations around Crab for the object-search scenario.

.. code-block:: bash

   python -m pytest tests/test_playwright.py --live -m 'prod or external' \
     -o addopts='' -p pytest_requirements --browser=firefox --tb=short \
     --allure-no-capture \
     --alluredir="$CI_PROJECT_DIR/suss-results/allure-results" \
     --junitxml="$CI_PROJECT_DIR/suss-results/report.xml"

Use a 20-minute timeout and serialize jobs sharing the account with a resource
group. Retain ``suss-results/`` using ``artifacts: when: always``, declare its
``report.xml`` as the JUnit report, and preserve pytest's failure status.

External outages fail the live run intentionally. Keep tracing, video, automated
screenshots, and ``--showlocals`` disabled to protect credentials and tokens.
