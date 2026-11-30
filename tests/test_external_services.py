"""Check browser isolation without contacting external services."""

from unittest.mock import Mock, patch

import allure
import pytest

from tests.conftest import page as browser_page


@pytest.mark.parametrize("mode", ["mocked", "live"])
def test_external_service_routes(mode):
    with allure.step("Configure the resolver mode"):
        browser = Mock()
        config = Mock()
        config.getoption.return_value = False
        fixture = browser_page.__wrapped__(browser, mode, config)
        assert next(fixture) is browser
        routes = dict(call.args for call in browser.route.call_args_list)

    with allure.step("Verify live opt-in or deterministic resolver responses"):
        if mode == "live":
            assert "**/api/object_resolve" not in routes
            assert "**/api/object_suggest?*" not in routes
        else:
            for name, flag, service, ra, dec in [
                ("crab", "use_simbad", "SIMBAD", 83.633083, 22.0145),
                ("Mrk 501", "use_ned", "NED", 253.467569, 39.760169),
            ]:
                route = Mock()
                route.request.post_data_json = {"object_name": name, flag: True}
                routes["**/api/object_resolve"](route)
                result = route.fulfill.call_args.kwargs["json"]["results"][0]
                assert (result["service"], result["ra"], result["dec"]) == (service, ra, dec)
            route.request.post_data_json = {"object_name": "unknown", "use_simbad": True}
            routes["**/api/object_resolve"](route)
            assert route.fulfill.call_args.kwargs["json"] == {"results": []}
            routes["**/api/object_suggest?*"](route)
            assert route.fulfill.call_args.kwargs["json"] == {"results": [], "complete": True}

    with allure.step("Verify external assets are blocked only in isolated mode"):
        for pattern in [
            "https://aladin.u-strasbg.fr/AladinLite/**",
            "https://fonts.googleapis.com/**",
            "https://fonts.gstatic.com/**",
        ]:
            if mode == "live":
                assert pattern not in routes
            else:
                route = Mock()
                routes[pattern](route)
                route.abort.assert_called_once_with()

    with patch("tests.conftest.allure.attach"):
        with pytest.raises(StopIteration):
            next(fixture)


def test_live_browser_has_no_interception_or_capture():
    with allure.step("Verify live requests and credentials are never captured"):
        browser = Mock()
        config = Mock()
        config.getoption.return_value = True
        fixture = browser_page.__wrapped__(browser, "mocked", config)
        assert next(fixture) is browser
        with patch("tests.conftest.allure.attach") as attach:
            with pytest.raises(StopIteration):
                next(fixture)
            attach.assert_not_called()
        browser.route.assert_not_called()
        browser.on.assert_not_called()
