import pytest

from app.integrations import tms_client as t
from app.services.resolution import fetch_ndr_context


class FakeTMSClient:
    def __init__(self, ndr=None, shipment=None, ndr_error=None, shipment_error=None):
        self.ndr = ndr
        self.shipment = shipment
        self.ndr_error = ndr_error
        self.shipment_error = shipment_error
        self.calls = []

    def get_ndr(self, awb):
        self.calls.append(("ndr", awb))
        if self.ndr_error:
            raise self.ndr_error
        return self.ndr

    def get_shipment(self, awb):
        self.calls.append(("shipment", awb))
        if self.shipment_error:
            raise self.shipment_error
        return self.shipment


VALID_NDR = {
    "ndr_id": "NDR-1",
    "awb": "AWB-1",
    "reason_code": "ADDRESS_ISSUE",
    "payment_mode": "COD",
}
VALID_SHIPMENT = {"awb": "AWB-1", "city": "Bengaluru"}


@pytest.mark.parametrize(
    "error",
    [
        t.AuthError("not exposed"),
        t.PermissionDeniedError("not exposed"),
        t.NotFoundError("NDR"),
        t.RateLimitError("not exposed", 429),
        t.TransientError("not exposed", 503),
        t.MalformedResponseError("not exposed", 200),
    ],
)
def test_context_fetch_propagates_tms_read_errors(error):
    client = FakeTMSClient(ndr_error=error)
    with pytest.raises(type(error)) as raised:
        fetch_ndr_context(client, "AWB-1")
    assert raised.value is error
    assert client.calls == [("ndr", "AWB-1")]


def test_context_rejects_missing_ndr_instead_of_inventing_reason():
    client = FakeTMSClient(ndr={}, shipment=VALID_SHIPMENT)
    with pytest.raises(t.NotFoundError, match="NDR not found"):
        fetch_ndr_context(client, "AWB-1")
    assert client.calls == [("ndr", "AWB-1")]


def test_context_rejects_missing_shipment_instead_of_inventing_payment_mode():
    client = FakeTMSClient(ndr=VALID_NDR, shipment={})
    with pytest.raises(t.NotFoundError, match="shipment not found"):
        fetch_ndr_context(client, "AWB-1")


@pytest.mark.parametrize(
    "ndr,shipment,missing_field",
    [
        ({key: value for key, value in VALID_NDR.items() if key != "reason_code"}, VALID_SHIPMENT, "reason_code"),
        ({key: value for key, value in VALID_NDR.items() if key != "payment_mode"}, VALID_SHIPMENT, "payment_mode"),
    ],
)
def test_context_rejects_missing_required_tms_fields(ndr, shipment, missing_field):
    with pytest.raises(t.MalformedResponseError, match=missing_field):
        fetch_ndr_context(FakeTMSClient(ndr=ndr, shipment=shipment), "AWB-1")


def test_context_selects_matching_ndr_and_preserves_real_context():
    ndr = {
        "items": [
            {"ndr_id": "NDR-other", "awb": "AWB-other", "reason_code": "CUSTOMER_REFUSED"},
            {**VALID_NDR, "reason_code": "CUSTOMER_NOT_REACHABLE"},
        ]
    }
    client = FakeTMSClient(ndr=ndr, shipment=VALID_SHIPMENT)

    context = fetch_ndr_context(client, "AWB-1")

    assert context.ndr_id == "NDR-1"
    assert context.reason_code == "CUSTOMER_NOT_REACHABLE"
    assert context.payment_mode == "COD"
    assert context.city == "Bengaluru"


def test_context_rejects_unsupported_reason_instead_of_using_refusal_fallback():
    ndr = {**VALID_NDR, "reason_code": "UNRECOGNIZED_REASON"}

    with pytest.raises(t.MalformedResponseError, match="reason_code is unsupported"):
        fetch_ndr_context(FakeTMSClient(ndr=ndr, shipment=VALID_SHIPMENT), "AWB-1")


def test_customer_unavailable_is_normalized_to_supported_reason():
    ndr = {**VALID_NDR, "reason_code": "CUSTOMER_UNAVAILABLE"}

    context = fetch_ndr_context(FakeTMSClient(ndr=ndr, shipment=VALID_SHIPMENT), "AWB-1")

    assert context.reason_code == "CUSTOMER_NOT_REACHABLE"
