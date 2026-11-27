import logging
import os
import re
from pathlib import Path

import allure
import pytest
from playwright.sync_api import Page, expect

frontend_url = os.getenv("FRONTEND_URL")
if frontend_url is None:
    pytest.skip(
        "FRONTEND_URL is not set — skipping Playwright tests. "
        "Set it to the frontend URL, e.g. https://ctao-data-explorer.test.example"
    )

SCREENSHOTS_DIR = "/tmp/screenshots"
os.makedirs(SCREENSHOTS_DIR, exist_ok=True)


def _open_frontend(page: Page) -> None:
    page.goto(frontend_url, wait_until="domcontentloaded")
    expect(page.get_by_role("button", name="Login", exact=True)).to_be_visible(timeout=30000)
    expect(page.locator("#objectNameInput")).to_be_visible()


def _login(page: Page):
    """Login helper for tests that require an authenticated session.

    Clicks the Login button, fills in TEST_USER and TEST_PASSWORD on the IAM login form,
    submits, handles the IAM consent/approval page if it appears, and waits for the
    redirect back to the frontend.
    Skips if credentials are not set.
    """
    test_user = os.getenv("TEST_USER")
    test_password = os.getenv("TEST_PASSWORD")
    if not test_user or not test_password:
        pytest.skip("TEST_USER/TEST_PASSWORD not configured, skipping login test for now")
    login_button = page.get_by_role("button", name="Login", exact=True)
    expect(login_button).to_be_visible()
    login_button.click()
    expect(page.locator("#username")).to_be_visible()
    page.locator("#username").fill(test_user)
    page.locator("#password").fill(test_password)
    page.screenshot(path=f"{SCREENSHOTS_DIR}/login_before_submit.png")
    with page.expect_navigation(timeout=60000):
        page.get_by_role("button", name="Sign in", exact=True).click()
    page.screenshot(path=f"{SCREENSHOTS_DIR}/login_at_callback.png")
    # If the page is still on the IAM host, a consent/approval page is shown.
    # Click the approve button to complete the authorization flow.
    if "iam-ctao-data-explorer" in page.url:
        approve_button = page.get_by_role("button", name="Authorize", exact=True)
        expect(approve_button).to_be_visible(timeout=10000)
        with page.expect_navigation(timeout=60000):
            approve_button.click()
    # The callback redirects (307) to the frontend, so expect_navigation above
    # already follows it. Just wait for the actual frontend page to be fully loaded.
    if not page.url.startswith(frontend_url):
        page.wait_for_url(f"{frontend_url}**", timeout=60000)
    expect(page.get_by_role("link", name="Profile", exact=True)).to_be_visible(timeout=30000)
    page.screenshot(path=f"{SCREENSHOTS_DIR}/login_after_redirect.png")


def _resolve_object(page: Page, name: str) -> None:
    page.locator("#objectNameInput").fill(name)
    resolve_button = page.get_by_role("button", name="Resolve", exact=True)
    expect(resolve_button).to_be_visible()
    with page.expect_response(
        lambda response: (
            response.url.endswith("/object_resolve") and response.request.method == "POST"
        ),
        timeout=30000,
    ) as resolution:
        resolve_button.click()
    response = resolution.value
    assert response.ok, f"Object resolution HTTP {response.status}: {response.text()}"
    assert response.json().get("results"), (
        f"Object resolution returned no results: {response.text()}"
    )


def _resolve_crab_with_sdc_radius(page: Page, radius: str = "40") -> None:
    _resolve_object(page, "crab")

    expect(page.locator("#coord1Input")).not_to_have_value("")
    expect(page.locator("#coord2Input")).not_to_have_value("")

    # The SDC ObsCore table does not contain rows within the old default
    # 5 deg radius around Crab. Use a wider radius to keep the e2e tests
    # focused on result/basket/download UI behavior.
    page.locator("#radiusInput").fill(radius)


@pytest.mark.verifies_requirement("CTAO_-CTAO_REQ-2648")
@allure.title("Successful IAM login displays restricted navigation tabs")
def test_login(page: Page):
    """Authenticate via IAM and verify restricted tabs appear after login.

    Steps:
    1. Navigate to the frontend.
    2. Assert restricted tabs (My Basket, Preview Jobs, etc.) are absent initially.
    3. Authenticate via IAM.
    4. Assert all tabs (Search, Results, My Basket, Preview Jobs, Query Store, Profile)
       are visible after successful login.
    """
    with allure.step("Navigate to frontend and verify restricted tabs are absent"):
        _open_frontend(page)
        for tab in ["My Basket", "Preview Jobs", "Query Store", "Profile"]:
            expect(page.get_by_role("link", name=tab, exact=True)).to_have_count(0)
        fn = f"{SCREENSHOTS_DIR}/test_login_before.png"
        s = page.screenshot(path=fn)
        allure.attach(
            s,
            name="Before Login",
            attachment_type=allure.attachment_type.PNG,
        )

    with allure.step("Authenticate via IAM"):
        _login(page)

    with allure.step("Verify all tabs are visible after login"):
        fn = f"{SCREENSHOTS_DIR}/test_login_after.png"
        s = page.screenshot(path=fn)
        allure.attach(
            s,
            name="After Login",
            attachment_type=allure.attachment_type.PNG,
        )
        for tab in ["Search", "Results", "My Basket", "Preview Jobs", "Query Store", "Profile"]:
            expect(page.get_by_role("link", name=tab, exact=True)).to_be_visible()


@pytest.mark.verifies_requirement("CTAO_-CTAO_REQ-2649")
@allure.title("Logout hides restricted navigation tabs")
def test_logout(page: Page):
    """Log out and verify restricted tabs are no longer visible.

    Steps:
    1. Log in.
    2. Assert all tabs are visible after login.
    3. Click Logout, wait for IAM logout, and return to the frontend if needed.
    4. Assert restricted tabs (My Basket, Preview Jobs, etc.) are hidden.
    5. Assert public tabs (Search, Results) remain visible.
    """
    with allure.step("Log in and verify all tabs are visible"):
        _open_frontend(page)
        _login(page)
        for tab in ["Search", "Results", "My Basket", "Preview Jobs", "Query Store", "Profile"]:
            expect(page.get_by_role("link", name=tab, exact=True)).to_be_visible()
        fn = f"{SCREENSHOTS_DIR}/test_logout_logged_in.png"
        s = page.screenshot(path=fn)
        allure.attach(
            s,
            name="Logged In",
            attachment_type=allure.attachment_type.PNG,
        )

    with allure.step("Complete IAM logout and return to frontend"):
        logout_button = page.get_by_role("button", name="Logout", exact=True)
        expect(logout_button).to_be_visible()
        with page.expect_navigation(wait_until="domcontentloaded", timeout=60000):
            logout_button.click()
        if not page.url.startswith(frontend_url):
            # IAM 1.14 ends its logout flow at the login page without redirecting back.
            expect(page).to_have_url(re.compile(r"/login\?logout(?:&|$)"))
            expect(page.locator("#username")).to_be_visible()
            _open_frontend(page)
        expect(page.get_by_role("button", name="Login", exact=True)).to_be_visible(timeout=30000)

    with allure.step("Verify restricted tabs are hidden, public tabs remain"):
        for tab in ["My Basket", "Preview Jobs", "Query Store", "Profile"]:
            expect(page.get_by_role("link", name=tab, exact=True)).to_have_count(0)
        expect(page.get_by_role("link", name="Search", exact=True)).to_be_visible()
        expect(page.get_by_role("link", name="Results", exact=True)).to_be_visible()
        fn = f"{SCREENSHOTS_DIR}/test_logout_after.png"
        s = page.screenshot(path=fn)
        allure.attach(
            s,
            name="After Logout",
            attachment_type=allure.attachment_type.PNG,
        )


@pytest.mark.verifies_requirement("CTAO_-CTAO_REQ-2648")
@allure.title("Login sets a non-empty XSRF token")
def test_csrf_cookie_set_after_login(page: Page):
    """Check that the XSRF-TOKEN cookie is absent before login and set afterwards.

    Steps:
    1. Navigate to frontend and read browser cookies.
    2. Assert XSRF-TOKEN is absent before login.
    3. Log in.
    4. Read cookies again.
    5. Assert XSRF-TOKEN is present and non-empty after login.
    """
    with allure.step("Navigate to frontend and assert XSRF-TOKEN cookie is absent"):
        _open_frontend(page)
        cookies = page.context.cookies()
        xsrf_before = [c for c in cookies if c["name"] == "XSRF-TOKEN"]
        assert len(xsrf_before) == 0, "XSRF-TOKEN should not be set before login"

    with allure.step("Log in via IAM"):
        _login(page)

    with allure.step("Assert XSRF-TOKEN cookie is present and non-empty after login"):
        cookies = page.context.cookies()
        xsrf = [c for c in cookies if c["name"] == "XSRF-TOKEN"]
        assert len(xsrf) == 1, "XSRF-TOKEN must be set after login"
        assert len(xsrf[0]["value"]) > 0, "XSRF-TOKEN must be non-empty"


@allure.title("Authenticated user can add a search result to the active basket")
def test_authenticated_basket_add(page: Page):
    """Login, search for target, create an active basket, add to it, and verify.

    Steps:
    1. Navigate to frontend and log in.
    2. Enter "crab", resolve coordinates via SIMBAD, and click Search.
    3. Wait for results table rows (`.rdt_TableRow`) to appear.
    4. Select the first row checkbox, click "Add 1 selected" — expect "no active basket" error.
    5. Visit My Basket to create/activate "Basket 1".
    6. Return to Results, wait for rows, find a row not yet in basket (filtering for
       "Add" button rather than "In Basket"), and click it.
    7. Assert success message matching "Added obs_id=<id> to active basket successfully!".
    8. Navigate to My Basket and assert the observation appears.
    """
    with allure.step("Log in, resolve source crab"):
        _open_frontend(page)
        _login(page)
        _resolve_crab_with_sdc_radius(page)

    with allure.step("Run search and wait for results rows"):
        search_button = page.get_by_role("button", name="Search", exact=True)
        expect(search_button).to_be_enabled()
        search_button.click()
        page.wait_for_function("window.location.href.includes('results')", timeout=15000)
        page.wait_for_selector(".rdt_TableRow", state="visible", timeout=60000)

    with allure.step("Select first row and attempt Add — expect no active basket error"):
        page.locator(".rdt_TableRow").first.locator('input[type="checkbox"]').click()
        page.wait_for_timeout(500)
        add_btn = page.get_by_role("button", name="Add 1 selected")
        expect(add_btn).to_be_enabled()
        add_btn.click()
        alert = page.locator(".alert-info")
        expect(alert).to_be_visible()
        expect(alert).to_have_text("Please select an active basket group first!")

    with allure.step("Visit My Basket to create active basket, return and add observation"):
        my_basket_link = page.get_by_role("link", name="My Basket", exact=True)
        expect(my_basket_link).to_be_visible()
        my_basket_link.click()
        results_link = page.get_by_role("link", name="Results", exact=True)
        expect(results_link).to_be_visible()
        results_link.click()
        page.wait_for_function("window.location.href.includes('results')", timeout=15000)
        page.wait_for_selector(".rdt_TableRow", state="visible", timeout=60000)
        page.locator(".rdt_TableRow").filter(
            has=page.get_by_role("button", name="Add")
        ).first.get_by_role("button", name="Add").click()
        alert = page.locator(".alert-info")
        expect(alert).to_be_visible()
        expect(alert).to_have_text(re.compile(r"Added obs_id=\d+ to active basket successfully!"))

    with allure.step("Navigate to My Basket and verify observation appears"):
        my_basket_link = page.get_by_role("link", name="My Basket", exact=True)
        my_basket_link.click()
        expect(page.get_by_text(re.compile(r"Obs\. id:"), exact=False).first).to_be_visible()


@pytest.mark.verifies_requirement("CTAO_-CTAO_REQ-3092")
@allure.title("Object name search displays matching observations")
@pytest.mark.parametrize(
    "resolver_mode",
    ["mocked", pytest.param("live", marks=pytest.mark.external)],
    indirect=True,
)
def test_query_by_object_name(page: Page, resolver_mode):
    """Query observations by astronomical object name and verify results are shown.

    The SDC test table does not currently return rows within the default 5 deg
    radius around Crab, so the test uses a wider radius after resolving the source.

    Steps:
    1. Navigate to the frontend.
    2. Assert the page title contains "CTAO Data Explorer".
    3. Enter "crab" in the object name input and click Resolve.
    4. Assert coordinates are populated after resolution.
    5. Click Search.
    6. Assert the URL navigates to the /results page.
    7. Assert no unexpected warning is displayed.
    """
    with allure.step("Navigate to frontend and verify title"):
        _open_frontend(page)

        logging.info(f"Page title: {page.title()}")

        assert "CTAO Data Explorer" in page.title()

        fn = f"{SCREENSHOTS_DIR}/test_frontend_screenshot_1_initial.png"
        s = page.screenshot(path=fn)

        allure.attach(
            s,
            name="Initial Page",
            attachment_type=allure.attachment_type.PNG,
        )

    with allure.step("Fill in object name and resolve to coordinates"):
        _resolve_crab_with_sdc_radius(page)

        fn = f"{SCREENSHOTS_DIR}/test_frontend_screenshot_2_resolve.png"
        s = page.screenshot(path=fn)
        allure.attach(
            s,
            name="Resolved Coordinates",
            attachment_type=allure.attachment_type.PNG,
        )

    with allure.step("Run search and verify results"):
        search_button = page.get_by_role("button", name="Search", exact=True)
        expect(search_button).to_be_visible()
        expect(search_button).to_be_enabled()
        search_button.click()

        page.wait_for_url("**/results**")
        expect(page.locator(".rdt_TableRow").first).to_be_visible(timeout=60000)
        expect(
            page.locator(".alert-warning").filter(
                has_not_text=re.compile(r"^Sky viewer temporarily disabled\.$")
            )
        ).to_have_count(0)

        fn = f"{SCREENSHOTS_DIR}/test_frontend_screenshot_3_search.png"
        s = page.screenshot(path=fn)
        allure.attach(
            s,
            name="Search Results",
            attachment_type=allure.attachment_type.PNG,
        )


@pytest.mark.verifies_requirement("CTAO_-CTAO_REQ-3092")
@allure.title("Resolve coordinates for an object name via NED")
@pytest.mark.parametrize(
    "resolver_mode",
    ["mocked", pytest.param("live", marks=pytest.mark.external)],
    indirect=True,
)
def test_resolve_coordinates_by_ned(page: Page, resolver_mode):
    """Resolve coordinates for an object name via NED and verify both deg and hms/dms formats.
    Steps:
    1. Navigate to the frontend.
    2. Uncheck SIMBAD, check NED as resolution service.
    3. Enter "Mrk 501" in the object name input and click Resolve.
    4. Assert decimal-degree coordinates: RA≈253.467569 (±0.005 deg), Dec≈39.760169 (±0.005 deg).
    5. Switch coordinate system to Equatorial (hms/dms).
    6. Assert hms/dms coordinates: RA matches "16 53 XX.x", Dec matches "+39 45 XX.x".
    """
    with allure.step("Navigate and select NED resolution"):
        _open_frontend(page)
        page.locator("#useSimbadCheck").uncheck()
        page.locator("#useNedCheck").check()

    with allure.step('Enter "Mrk 501" and resolve via NED'):
        _resolve_object(page, "Mrk 501")

    with allure.step("Assert decimal-degree coordinates"):
        coord1_input = page.locator("#coord1Input")
        coord2_input = page.locator("#coord2Input")
        expect(coord1_input).not_to_have_value("")
        expect(coord2_input).not_to_have_value("")
        ra_val = float(coord1_input.input_value())
        dec_val = float(coord2_input.input_value())
        assert abs(ra_val - 253.467569) < 0.005, f"RA out of tolerance: {ra_val}"
        assert abs(dec_val - 39.760169) < 0.005, f"Dec out of tolerance: {dec_val}"

    with allure.step("Switch to Equatorial (hms/dms) and assert format"):
        page.get_by_role("button", name=re.compile(r"Equatorial.*hms")).click()
        expect(coord1_input).to_have_value(re.compile(r"^16 53 [\d.]+"))
        expect(coord2_input).to_have_value(re.compile(r"^\+39 45 [\d.]+"))


@pytest.mark.verifies_requirement("CTAO_-CTAO_REQ-3090")
@allure.title("Sky coordinate search displays matching observations")
def test_query_by_sky_coordinates(page: Page):
    """Query observations by sky coordinates and verify results appear in the data table.

    Steps:
    1. Navigate to the frontend.
    2. Enter RA=83.63, Dec=22.01 (Crab Nebula), radius=40 deg.
    3. Click Search.
    4. Assert the URL navigates to the /results page.
    5. Assert at least one `.rdt_TableRow` is rendered (results table populated).
    """
    with allure.step("Navigate and enter sky coordinates (RA=83.63, Dec=22.01, radius=3)"):
        _open_frontend(page)
        page.locator("#coord1Input").fill("83.63")
        page.locator("#coord2Input").fill("22.01")
        page.locator("#radiusInput").fill("40")

    with allure.step("Click Search and assert navigation to /results"):
        search_button = page.get_by_role("button", name="Search", exact=True)
        expect(search_button).to_be_enabled()
        search_button.click()
        try:
            page.wait_for_url("**/results**", timeout=10000)
        except Exception:
            page.screenshot(path=f"{SCREENSHOTS_DIR}/sky_search_timeout.png")
            logging.error("Search did not navigate to /results; checking for error alerts")
            raise

    with allure.step("Assert at least one results row is rendered"):
        expect(page.locator(".rdt_TableRow")).not_to_have_count(0, timeout=60000)


@pytest.mark.verifies_requirement("CTAO_-CTAO_REQ-2646")
@allure.title("Search with no matching observations displays a warning")
def test_no_results_warning(page: Page):
    """Search with coordinates that match no observations and verify the warning message.

    Steps:
    1. Navigate to the frontend.
    2. Enter RA=0, Dec=0, radius=0.01 deg (no observations there).
    3. Click Search.
    4. Assert an .alert-warning message displays:
       "No results were found for the given search criteria."
    """
    with allure.step(
        "Navigate and enter coordinates with no observations (RA=0, Dec=0, radius=0.01)"
    ):
        _open_frontend(page)
        page.locator("#coord1Input").fill("0")
        page.locator("#coord2Input").fill("0")
        page.locator("#radiusInput").fill("0.01")

    with allure.step("Click Search and assert no-results warning"):
        search_button = page.get_by_role("button", name="Search", exact=True)
        expect(search_button).to_be_enabled()
        search_button.click()
        alert = page.locator(".alert-warning").filter(
            has_text="No results were found for the given search criteria."
        )
        expect(alert).to_be_visible()
        expect(alert).to_contain_text("No results were found for the given search criteria.")


@pytest.mark.verifies_requirement("CTAO_-CTAO_REQ-3091")
@pytest.mark.download_workflow
@allure.title("Authorized download saves the selected file")
def test_download_file(page: Page, mock_dcache, tmp_path: Path):
    """Download a selected observation through local IAM and mock dCache."""
    with allure.step("Log in through IAM"):
        _open_frontend(page)
        _login(page)

    with allure.step("Search the synthetic catalogue around RA=83.63, Dec=22.01"):
        page.locator("#coord1Input").fill("83.63")
        page.locator("#coord2Input").fill("22.01")
        page.locator("#radiusInput").fill("5")
        with page.expect_response(lambda response: "/search_coords?" in response.url) as search:
            page.get_by_role("button", name="Search", exact=True).click()
        assert search.value.ok
        page.wait_for_url("**/results**")
        expect(page.locator(".rdt_TableRow").first).to_be_visible(timeout=60000)

    with allure.step("Click Download and verify the saved filename and contents"):
        button = page.locator("[data-testid='download-button']").first
        expect(button).to_be_visible()
        expect(button).to_be_enabled()
        get_count = mock_dcache.get_count
        with page.expect_download(timeout=60000) as transfer:
            with page.expect_response(
                lambda response: (
                    response.url.endswith("/auth/download/signed-urls")
                    and response.request.method == "POST"
                ),
                timeout=60000,
            ) as descriptor:
                button.click()
        assert descriptor.value.status == 200
        download = transfer.value
        assert download.failure() is None
        assert download.suggested_filename == "test-file.txt"
        saved_file = tmp_path / download.suggested_filename
        download.save_as(saved_file)
        assert saved_file.read_bytes() == b"mock dcache content\n"
        assert mock_dcache.get_count == get_count + 1

    with allure.step("Verify confirmation and Download button recovery"):
        expect(page.locator(".alert-info")).to_contain_text("Download started for obs_id=")
        expect(button).to_have_text("Download")
        expect(button).to_be_enabled()
        screenshot = page.screenshot(path=f"{SCREENSHOTS_DIR}/test_download_alert.png")
        allure.attach(
            screenshot, name="Download Complete", attachment_type=allure.attachment_type.PNG
        )

    with allure.step("Verify storage token claims received by mock dCache"):
        claims = mock_dcache.last_token
        assert claims is not None
        assert claims["scope"] == "storage.read:/public/"
        assert claims["aud"] == "https://wlcg.cern.ch/jwt/v1/any"
        assert claims["iss"] == "https://iam-ctao-data-explorer.test.example/"
        assert claims.get("wlcg.ver") == "1.0"


@pytest.mark.verifies_requirement("CTAO_-CTAO_REQ-2650")
@allure.title("User profile displays the authenticated user's name and email")
def test_view_user_profile(page: Page):
    """Log in and verify the user profile page displays correct user information.

    Steps:
    1. Navigate to the frontend and log in.
    2. Click the Profile navigation link.
    3. Assert the profile card (.card-body) is visible.
    4. Assert the user's name "SDC User" is displayed.
    5. Assert the user's email "sdc@test.example" is displayed.
    """
    with allure.step("Navigate and log in"):
        _open_frontend(page)
        _login(page)

    with allure.step("Click Profile and verify user info"):
        profile_link = page.get_by_role("link", name="Profile", exact=True)
        expect(profile_link).to_be_visible()
        profile_link.click()
        expect(page.locator(".card-body")).to_be_visible()
        fn = f"{SCREENSHOTS_DIR}/test_profile.png"
        s = page.screenshot(path=fn)
        allure.attach(
            s,
            name="Profile Page",
            attachment_type=allure.attachment_type.PNG,
        )
        expect(page.locator(".card-body")).to_be_visible()
        expect(page.get_by_text(re.compile(r"Name:\s*SDC User"))).to_be_visible()
        expect(page.get_by_text(re.compile(r"Email:\s*sdc@test\.example"))).to_be_visible()


@pytest.mark.verifies_requirement("CTAO_-CTAO_REQ-3091")
@pytest.mark.download_workflow
@allure.title("Unauthenticated download is blocked")
def test_download_file_without_login(page: Page, mock_dcache):
    """Verify that the UI and download relay reject an unauthenticated user."""
    with allure.step("Search the synthetic catalogue without logging in"):
        _open_frontend(page)
        page.locator("#coord1Input").fill("83.63")
        page.locator("#coord2Input").fill("22.01")
        page.locator("#radiusInput").fill("5")
        with page.expect_response(lambda response: "/search_coords?" in response.url) as search:
            page.get_by_role("button", name="Search", exact=True).click()
        assert search.value.ok
        page.wait_for_url("**/results**")
        expect(page.locator(".rdt_TableRow").first).to_be_visible(timeout=60000)

    with allure.step("Click Download and verify a login prompt without any transfer"):
        descriptor_requests = []
        downloads = []
        page.on(
            "request",
            lambda request: (
                descriptor_requests.append(request.url)
                if request.url.endswith("/auth/download/signed-urls") and request.method == "POST"
                else None
            ),
        )
        page.on("download", lambda download: downloads.append(download))
        get_count = mock_dcache.get_count
        page.locator("[data-testid='download-button']").first.click()
        expect(page.locator(".alert-info")).to_have_text("Please log in to download this file.")
        assert not descriptor_requests
        assert not downloads
        assert mock_dcache.get_count == get_count
        screenshot = page.screenshot(path=f"{SCREENSHOTS_DIR}/test_download_without_login.png")
        allure.attach(screenshot, name="Login Required", attachment_type=allure.attachment_type.PNG)

    with allure.step("Verify a direct unauthenticated download relay request returns HTTP 401"):
        response = page.context.request.post(
            f"{frontend_url.rstrip('/')}/auth/download/signed-urls",
            data={"files": ["https://localhost:9999/test-file.txt"], "validity": "PT1H"},
        )
        assert response.status == 401
        assert not downloads
        assert mock_dcache.get_count == get_count


@pytest.mark.verifies_requirement("CTAO_-CTAO_REQ-3091")
@pytest.mark.download_workflow
@allure.title("Authenticated but unauthorized download is blocked")
def test_download_file_without_permission():
    """Planned test; authorization policy and restricted account setup are pending."""
    with allure.step("Log in with an account without access to the selected file"):
        pass
    with allure.step("Search for and attempt to download the selected file"):
        pass
    with allure.step("Verify permission feedback and no saved file"):
        pass
    pytest.skip("Placeholder: authorization policy and restricted account setup are pending")


@pytest.mark.verifies_requirement("CTAO_-CTAO_REQ-3093")
@allure.title("Search observations by proposal ID")
def test_query_by_observational_project():
    """Planned test; implementation is pending."""
    with allure.step("Select an observational proposal"):
        pass
    with allure.step("Run search"):
        pass
    with allure.step("Verify results belong to the selected proposal"):
        pass
    pytest.skip("Placeholder: Observational project selection test is pending")


@pytest.mark.verifies_requirement("CTAO_-CTAO_REQ-3094")
@allure.title("Search observations within a time window")
def test_query_by_time_window():
    """Planned test; implementation is pending."""
    with allure.step("Enter 2028-01-01 through 2028-04-30 in the time search criteria"):
        pass
    with allure.step("Run search"):
        pass
    with allure.step("Verify results are within the January-April 2028 window"):
        pass
    pytest.skip("Placeholder: Time window selection test is pending")


@pytest.mark.verifies_requirement("CTAO_-CTAO_REQ-3095")
@allure.title("Search observations by zenith distance")
def test_query_by_zenith_distance():
    """Planned test; implementation is pending."""
    with allure.step("Enter the zenith distance range"):
        pass
    with allure.step("Run search"):
        pass
    with allure.step("Verify results fall within the selected range"):
        pass
    pytest.skip("Placeholder: Zenith distance selection test is pending")


@pytest.mark.verifies_requirement("CTAO_-CTAO_REQ-3096")
@allure.title(
    "Search combining multiple query selection (cone, time window, and observation conditions)"
)
def test_query_with_combined_criteria():
    """Planned test; search NGC 1275 with dark conditions in January 2028."""
    with allure.step("Resolve NGC 1275 and use a 5 deg cone radius"):
        pass
    with allure.step("Enable observation conditions; set Moon level and sky brightness to Dark"):
        pass
    with allure.step("Enter 2028-01-01 through 2028-01-31"):
        pass
    with allure.step("Run search"):
        pass
    with allure.step(
        "Verify results match the search cone, dark conditions, and January 2028 window"
    ):
        pass
    pytest.skip("Placeholder: Combined query selection test is pending")


@pytest.mark.verifies_requirement("CTAO_-CTAO_REQ-3097")
@allure.title("Search Target of Opportunity observations")
def test_query_by_target_of_opportunity():
    """Planned test; implementation is pending."""
    with allure.step("Select the Target of Opportunity attribute"):
        pass
    with allure.step("Run search"):
        pass
    with allure.step("Verify results match the selected attribute"):
        pass
    pytest.skip("Placeholder: Target of Opportunity selection test is pending")


@pytest.mark.download_workflow
@allure.title("Bulk manifest exported from a basket downloads verified HTTPS fixture files")
def test_bulk_download_export_and_execute(page: Page, manifest_download_fixture, tmp_path):
    pytest.importorskip(
        "sdc_download", reason="Install the sdc-download package for this cross-project test"
    )
    import json
    import subprocess
    import sys
    import uuid

    _open_frontend(page)
    _login(page)
    basket_name = f"bulk-e2e-{uuid.uuid4().hex[:10]}"
    page.get_by_role("link", name="My Basket", exact=True).click()
    page.get_by_placeholder("New basket name", exact=True).fill(basket_name)
    with page.expect_response(
        lambda response: (
            response.url.endswith("/basket/groups") and response.request.method == "GET"
        )
    ):
        page.get_by_role("button", name="Create", exact=True).click()
    current_basket = page.get_by_role("textbox", name="Current basket name")
    expect(current_basket).to_be_visible()
    if current_basket.input_value() != basket_name:
        page.get_by_text(basket_name, exact=True).click()
    expect(page.get_by_role("textbox", name="Current basket name")).to_have_value(basket_name)
    try:
        page.get_by_role("link", name="Search", exact=True).click()
        page.get_by_role("button", name="Observation Program", exact=False).click()
        page.locator('#collapseObsProgram input[type="text"]').first.fill("SS_016")
        page.get_by_role("button", name="Search", exact=True).click()
        rows = page.locator(".rdt_TableRow")
        expect(rows.nth(1)).to_be_visible(timeout=60000)
        for index in range(2):
            rows.nth(index).locator('input[type="checkbox"]').check()
        with page.expect_response(
            lambda response: (
                "/basket/items/bulk" in response.url and response.request.method == "POST"
            )
        ) as added:
            page.get_by_role("button", name="Add 2 selected", exact=True).click()
        assert added.value.ok
        page.get_by_role("link", name="My Basket", exact=True).click()
        expect(page.get_by_role("textbox", name="Current basket name")).to_have_value(basket_name)
        page.route("**/auth/downloads", manifest_download_fixture.create)
        page.route("**/auth/downloads/*/manifest*", manifest_download_fixture.manifest)
        page.get_by_role("button", name="Create download", exact=True).click()
        with page.expect_download(timeout=60000) as exported:
            page.get_by_role("button", name="Save manifest", exact=True).click()
        download = exported.value
        assert re.fullmatch(r"ctao-download-[a-f0-9]{32}\.ndjson", download.suggested_filename)
        manifest = tmp_path / download.suggested_filename
        download.save_as(manifest)
        assert "fixture-storage" not in manifest.read_text()
        output = tmp_path / "downloaded"
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "sdc_download.cli.main",
                str(manifest),
                "--output-dir",
                str(output),
                "--gateway",
                manifest_download_fixture.base,
                "--non-interactive",
                "--ca-file",
                str(manifest_download_fixture.cert),
            ],
            env={
                **os.environ,
                "SDC_TOKEN": "fixture-user",
                "NO_PROXY": "localhost,127.0.0.1",
            },
            text=True,
            capture_output=True,
            timeout=30,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        for name, data in manifest_download_fixture.contents.items():
            assert (output / name).read_bytes() == data
        assert sorted(manifest_download_fixture.requests) == sorted(
            (name, True) for name in manifest_download_fixture.contents
        )
        reports = list(output.glob("download-report-*.json"))
        assert len(reports) == 1
        report = json.loads(reports[0].read_text())
        assert report["manifest"] == manifest.name
        assert [item["status"] for item in report["results"]] == ["downloaded", "downloaded"]
        assert {item["filename"] for item in report["results"]} == set(
            manifest_download_fixture.contents
        )
        assert not list(output.glob(".sdc-*.part"))
        for credential in ("fixture-storage", "fixture-user"):
            assert credential not in reports[0].read_text() + result.stdout + result.stderr
    finally:
        page.unroute("**/auth/downloads", manifest_download_fixture.create)
        page.unroute("**/auth/downloads/*/manifest*", manifest_download_fixture.manifest)
        page.get_by_role("link", name="My Basket", exact=True).click()
        expect(page.get_by_role("textbox", name="Current basket name")).to_have_value(basket_name)
        page.get_by_role("button", name="Delete Basket", exact=True).click()
        page.get_by_role("button", name="Yes, delete", exact=True).click()
        expect(page.get_by_role("textbox", name="Current basket name")).not_to_have_value(
            basket_name
        )
