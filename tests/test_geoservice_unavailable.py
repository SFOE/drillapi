"""Tests for geoservice unavailability handling.

Verifies that when external cantonal geoservices fail (timeout, connection error,
invalid response), the backend returns a structured HTTP 200 response with
harmonized_value=98 and the canton identifier, instead of raising HTTPException(502).
Canton config is preserved so the frontend can access cantonal_energy_service_url.
"""

import httpx
import respx


def _mock_canton_identify(canton_code: str):
    """Mock the geo.admin.ch canton identification endpoint."""
    canton_response = {
        "results": [
            {
                "featureId": 1,
                "layerBodId": "ch.swisstopo.swissboundaries3d-kanton-flaeche.fill",
                "layerName": "Cantonal boundaries",
                "id": 1,
                "attributes": {"ak": canton_code},
            }
        ]
    }
    respx.get("https://api3.geo.admin.ch/rest/services/ech/MapServer/identify").mock(
        return_value=httpx.Response(
            200,
            json=canton_response,
            headers={"Content-Type": "application/json"},
        )
    )


@respx.mock
def test_wms_timeout_returns_structured_response(client):
    """When a WMS geoservice times out, return HTTP 200 with harmonized_value=98."""
    coord_x = 2574738
    coord_y = 1249285

    _mock_canton_identify("JU")

    respx.get("https://geoservices.jura.ch/wms").mock(
        side_effect=httpx.ConnectTimeout("Connection timed out")
    )

    response = client.get(f"/v1/drill-category/{coord_x}/{coord_y}")

    assert response.status_code == 200
    payload = response.json()
    assert payload["canton"] == "JU"
    assert payload["ground_category"]["harmonized_value"] == 98
    assert payload["ground_category"]["source_values"] == "geoservice unavailable"
    assert payload["result_detail"]["message"] == "External geoservice unavailable"
    assert payload["canton_config"] is not None
    assert payload["canton_config"]["name"] == "JU"


@respx.mock
def test_esri_connection_error_returns_structured_response(client):
    """When an ESRI REST geoservice has a connection error, return HTTP 200 with harmonized_value=98."""
    coord_x = 2582124
    coord_y = 1164966

    _mock_canton_identify("FR")

    respx.get(
        "https://maps.fr.ch/ags/rest/services/opendata/Admissibilite_des_sondes_geothermiques__SGV_/MapServer/0/query"
    ).mock(side_effect=httpx.ConnectError("Connection refused"))

    response = client.get(f"/v1/drill-category/{coord_x}/{coord_y}")

    assert response.status_code == 200
    payload = response.json()
    assert payload["canton"] == "FR"
    assert payload["ground_category"]["harmonized_value"] == 98
    assert payload["ground_category"]["source_values"] == "geoservice unavailable"
    assert payload["result_detail"]["message"] == "External geoservice unavailable"
    assert payload["canton_config"] is not None
    assert payload["canton_config"]["name"] == "FR"


@respx.mock
def test_wms_http_500_returns_structured_response(client):
    """When a WMS geoservice returns HTTP 500, return HTTP 200 with harmonized_value=98."""
    coord_x = 2574738
    coord_y = 1249285

    _mock_canton_identify("JU")

    respx.get("https://geoservices.jura.ch/wms").mock(
        return_value=httpx.Response(500, text="Internal Server Error")
    )

    response = client.get(f"/v1/drill-category/{coord_x}/{coord_y}")

    assert response.status_code == 200
    payload = response.json()
    assert payload["canton"] == "JU"
    assert payload["ground_category"]["harmonized_value"] == 98
    assert payload["ground_category"]["source_values"] == "geoservice unavailable"
    assert payload["canton_config"] is not None
    assert payload["canton_config"]["name"] == "JU"


@respx.mock
def test_successful_wms_still_works(client):
    """Successful WMS responses should still return normal suitability values (preservation)."""
    coord_x = 2574738
    coord_y = 1249285

    _mock_canton_identify("JU")

    with open("tests/data/wms/getfeatureinfo_ju.gml", "rb") as f:
        gml = f.read()

    respx.get("https://geoservices.jura.ch/wms").mock(
        return_value=httpx.Response(
            200,
            content=gml,
            headers={"Content-Type": "application/vnd.ogc.gml"},
        )
    )

    response = client.get(f"/v1/drill-category/{coord_x}/{coord_y}")

    assert response.status_code == 200
    payload = response.json()
    assert payload["ground_category"]["harmonized_value"] == 1
    assert payload["result_detail"]["message"] == "Success"


@respx.mock
def test_canton_preserved_in_geoservice_failure(client):
    """Canton identifier and config must be preserved in the response when geoservice fails."""
    coord_x = 2574738
    coord_y = 1249285

    _mock_canton_identify("JU")

    respx.get("https://geoservices.jura.ch/wms").mock(
        side_effect=httpx.ReadTimeout("Read timed out")
    )

    response = client.get(f"/v1/drill-category/{coord_x}/{coord_y}")

    assert response.status_code == 200
    payload = response.json()
    # Canton must be preserved
    assert payload["canton"] == "JU"
    # Canton config preserved so frontend can access cantonal_energy_service_url
    assert payload["canton_config"] is not None
    assert payload["canton_config"]["name"] == "JU"
    assert payload["canton_config"]["cantonal_energy_service_url"] is not None
    assert payload["ground_category"]["harmonized_value"] == 98


# --- Geo-blocking (cantonal geoservices refusing requests from outside CH) ---
#
# BE drops connections coming from outside Switzerland (our Lambda runs in
# eu-central-1). These cases must surface as a cantonal geoservice problem (98),
# with the canton config (energy service / geoportal links) preserved, and
# never as an application error (HTTP 500 -> "Application error" in frontend).

BE_COORDS = (2599525, 1201544)
BE_WMS_URL = (
    "https://www.geoservice.apps.be.ch/geoservice3/services/a42geo/"
    "of_utilitiescommunication01_de_ms_wms/MapServer/WMSServer"
)


def _assert_cantonal_failure(payload: dict, canton: str):
    assert payload["canton"] == canton
    assert payload["ground_category"]["harmonized_value"] == 98
    assert payload["ground_category"]["source_values"] == "geoservice unavailable"
    assert payload["result_detail"]["message"] == "External geoservice unavailable"
    # Links the frontend shows to the user must be present
    assert payload["canton_config"]["cantonal_energy_service_url"].startswith(
        "https://"
    )
    assert payload["canton_config"]["thematic_geoportal_url"].startswith("https://")


@respx.mock
def test_geoblocked_connection_dropped_returns_98(client):
    """A dropped/refused connection (BE geo-blocking) returns 98 with a clear detail."""
    _mock_canton_identify("BE")
    respx.get(BE_WMS_URL).mock(
        side_effect=httpx.ConnectError("All connection attempts failed")
    )

    response = client.get(f"/v1/drill-category/{BE_COORDS[0]}/{BE_COORDS[1]}")

    assert response.status_code == 200
    payload = response.json()
    _assert_cantonal_failure(payload, "BE")
    assert "outside Switzerland" in payload["result_detail"]["detail"]


@respx.mock
def test_geoblocked_connect_timeout_returns_98(client):
    """A connection that hangs (packets silently dropped) returns 98."""
    _mock_canton_identify("BE")
    respx.get(BE_WMS_URL).mock(side_effect=httpx.ConnectTimeout("timed out"))

    response = client.get(f"/v1/drill-category/{BE_COORDS[0]}/{BE_COORDS[1]}")

    assert response.status_code == 200
    payload = response.json()
    _assert_cantonal_failure(payload, "BE")
    assert "unreachable" in payload["result_detail"]["detail"]


@respx.mock
def test_geoblocked_http_403_returns_98(client):
    """An HTTP 403 from a WAF / geo-blocking rule returns 98 with 'denied access'."""
    _mock_canton_identify("BE")
    respx.get(BE_WMS_URL).mock(
        return_value=httpx.Response(403, text="<html>Access denied</html>")
    )

    response = client.get(f"/v1/drill-category/{BE_COORDS[0]}/{BE_COORDS[1]}")

    assert response.status_code == 200
    payload = response.json()
    _assert_cantonal_failure(payload, "BE")
    assert "HTTP 403" in payload["result_detail"]["detail"]
    assert "outside Switzerland" in payload["result_detail"]["detail"]


@respx.mock
def test_html_block_page_with_http_200_returns_98(client):
    """An HTML block page served with HTTP 200 (invalid GeoJSON) returns 98, not 500."""
    _mock_canton_identify("BE")
    respx.get(BE_WMS_URL).mock(
        return_value=httpx.Response(
            200,
            text="<html><body>Request blocked</body></html>",
            headers={"Content-Type": "text/html"},
        )
    )

    response = client.get(f"/v1/drill-category/{BE_COORDS[0]}/{BE_COORDS[1]}")

    assert response.status_code == 200
    payload = response.json()
    _assert_cantonal_failure(payload, "BE")
    assert "invalid response" in payload["result_detail"]["detail"]


@respx.mock
def test_invalid_xml_from_wms_returns_98(client):
    """Unparseable GML from a cantonal WMS returns 98, not 500."""
    _mock_canton_identify("JU")
    respx.get("https://geoservices.jura.ch/wms").mock(
        return_value=httpx.Response(200, text="<html>Maintenance</html><<")
    )

    response = client.get("/v1/drill-category/2574738/1249285")

    assert response.status_code == 200
    payload = response.json()
    assert payload["ground_category"]["harmonized_value"] == 98
    assert "invalid response" in payload["result_detail"]["detail"]


def test_cantonal_connect_timeout_is_short():
    """Unreachable services must fail well below the frontend's request timeout."""
    from drillapi.services.processing import CANTONAL_GEOSERVICE_TIMEOUT

    assert CANTONAL_GEOSERVICE_TIMEOUT.connect <= 5.0


# --- ArcGIS REST errors returned as HTTP 200 (e.g. GE: service moved/removed) ---

GE_QUERY_URL = (
    "https://vector.sitg.ge.ch/arcgis/rest/services/"
    "GOL_EXPLOITATION_GEOTHERMIE/FeatureServer/0/query"
)
GE_COORDS = (2510785, 1121097)


@respx.mock
def test_esri_error_body_with_http_200_returns_98(client):
    """ArcGIS 'service not found' (HTTP 200 + error body) must be 98, not 4/Success."""
    _mock_canton_identify("GE")
    respx.get(GE_QUERY_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "error": {
                    "code": 404,
                    "message": "Service Hosted/GOL_EXPLOITATION_GEOTHERMIE/MapServer not found ",
                    "details": [],
                }
            },
        )
    )

    response = client.get(f"/v1/drill-category/{GE_COORDS[0]}/{GE_COORDS[1]}")

    assert response.status_code == 200
    payload = response.json()
    assert payload["canton"] == "GE"
    assert payload["ground_category"]["harmonized_value"] == 98
    assert payload["result_detail"]["message"] == "External geoservice unavailable"
    assert "ArcGIS 404" in payload["result_detail"]["detail"]
    assert "not found" in payload["result_detail"]["detail"]
    assert payload["canton_config"]["cantonal_energy_service_url"].startswith(
        "https://"
    )


@respx.mock
def test_esri_valid_empty_result_is_still_unknown(client):
    """A valid answer with no feature is not an error: category 4 (unknown)."""
    _mock_canton_identify("GE")
    respx.get(GE_QUERY_URL).mock(
        return_value=httpx.Response(200, json={"features": []})
    )

    response = client.get(f"/v1/drill-category/{GE_COORDS[0]}/{GE_COORDS[1]}")

    assert response.status_code == 200
    payload = response.json()
    assert payload["ground_category"]["harmonized_value"] == 4
    assert payload["result_detail"]["message"] == "Success"


@respx.mock
def test_esri_ge_sector_maps_to_category(client):
    """A SECTEUR attribute from the SITG layer maps through the GE config."""
    _mock_canton_identify("GE")
    respx.get(GE_QUERY_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "features": [
                    {
                        "attributes": {
                            "SECTEUR": "Sondes géothermiques verticales (système fermé)"
                        }
                    }
                ]
            },
        )
    )

    response = client.get(f"/v1/drill-category/{GE_COORDS[0]}/{GE_COORDS[1]}")

    assert response.status_code == 200
    assert response.json()["ground_category"]["harmonized_value"] == 1
