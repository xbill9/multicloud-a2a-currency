"""Transport-free tests of the shared client behaviour.

Every stack inherits timing, error mapping, and parsing from A2AQuoteClient,
so exercising the base against a stubbed ``_send`` covers all three without a
network, credentials, or vendor SDKs.
"""

import threading
from contextlib import contextmanager
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
import pytest

from clients import CLIENT_STACKS, load_client
from clients.base import A2AQuoteClient
from coordinator.errors import AdapterError, FailureKind
from coordinator.models import ConversionRequest

REPLY = (
    '{"source_currency": "USD", "target_currency": "EUR", '
    '"rate": 0.92, "converted_amount": 92.0}\n'
    '{"source_currency": "USD", "target_currency": "GBP", '
    '"rate": 0.79, "converted_amount": 79.0}'
)


class StubClient(A2AQuoteClient):
    stack = "stub"

    def __init__(self, reply=REPLY, *, raises=None, **kwargs):
        super().__init__("http://stub.invalid", **kwargs)
        self._reply = reply
        self._raises = raises

    async def _send(self, prompt: str) -> str:
        self.last_prompt = prompt
        if self._raises:
            raise self._raises
        return self._reply


def request(*targets: str) -> ConversionRequest:
    return ConversionRequest(
        amount=Decimal(100), source_currency="USD", target_currencies=list(targets)
    )


async def test_parses_one_quote_per_target():
    quotes = await StubClient().convert(request("EUR", "GBP"))

    assert [quote.target_currency for quote in quotes] == ["EUR", "GBP"]
    assert quotes[0].converted_amount == Decimal("92.0")
    assert quotes[0].latency_ms >= 0


async def test_prompt_names_every_target():
    client = StubClient()
    await client.convert(request("EUR", "GBP"))

    assert "EUR, GBP" in client.last_prompt
    assert "100" in client.last_prompt


async def test_prose_around_the_json_is_tolerated():
    reply = f"Sure! Here are the rates:\n{REPLY}\nLet me know if you need more."
    quotes = await StubClient(reply).convert(request("EUR", "GBP"))

    assert len(quotes) == 2


async def test_missing_target_is_a_protocol_failure():
    with pytest.raises(AdapterError) as exc:
        await StubClient().convert(request("EUR", "JPY"))

    assert exc.value.kind is FailureKind.PROTOCOL
    assert "JPY" in str(exc.value)


async def test_http_401_maps_to_authentication():
    failure = httpx.HTTPStatusError(
        "denied",
        request=httpx.Request("POST", "http://stub.invalid"),
        response=httpx.Response(401),
    )
    with pytest.raises(AdapterError) as exc:
        await StubClient(raises=failure).convert(request("EUR"))

    assert exc.value.kind is FailureKind.AUTHENTICATION


async def test_http_503_maps_to_transport():
    failure = httpx.HTTPStatusError(
        "unavailable",
        request=httpx.Request("POST", "http://stub.invalid"),
        response=httpx.Response(503),
    )
    with pytest.raises(AdapterError) as exc:
        await StubClient(raises=failure).convert(request("EUR"))

    assert exc.value.kind is FailureKind.TRANSPORT


async def test_connection_refused_maps_to_transport():
    with pytest.raises(AdapterError) as exc:
        await StubClient(raises=httpx.ConnectError("refused")).convert(request("EUR"))

    assert exc.value.kind is FailureKind.TRANSPORT


async def test_unknown_sdk_exception_maps_to_protocol_with_its_type():
    with pytest.raises(AdapterError) as exc:
        await StubClient(raises=RuntimeError("card is malformed")).convert(request("EUR"))

    assert exc.value.kind is FailureKind.PROTOCOL
    assert "RuntimeError" in str(exc.value)


def test_registry_rejects_unknown_stack():
    with pytest.raises(ValueError, match="unknown client stack"):
        load_client("langchain", "http://stub.invalid")


def test_every_declared_stack_is_constructible_or_reports_a_missing_sdk():
    """A stack whose SDK is absent must raise ImportError, not ValueError."""
    for stack in CLIENT_STACKS:
        try:
            client = load_client(stack, "http://stub.invalid")
        except ImportError:
            continue
        assert client.stack == stack
        assert client.endpoint == "http://stub.invalid"


class _Unauthorized(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(401)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


@contextmanager
def unauthorized_server():
    server = HTTPServer(("127.0.0.1", 0), _Unauthorized)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()


async def test_a_401_on_the_card_fetch_is_authentication_not_protocol():
    """Regression from the first authenticated deploy.

    a2a-sdk wraps the card fetch's HTTPStatusError in its own
    AgentCardResolutionError, so catching only the httpx type filed a real 401
    as a protocol failure -- the matrix pointing at the wrong layer entirely.
    Driven against a real 401 rather than a synthetic exception chain, because
    the shape of that chain is the vendor's choice and can change.
    """
    # Skip on the *vendor* module, not the wrapper. clients.a2a_sdk imports a2a
    # lazily, so importorskip on the wrapper succeeds with a2a-sdk uninstalled
    # and the resulting ModuleNotFoundError comes back classified as `protocol`
    # -- an environment problem wearing an interop problem's clothes, which is
    # the one thing this instrument must never do.
    pytest.importorskip("a2a")
    a2a_sdk = pytest.importorskip("clients.a2a_sdk")

    with unauthorized_server() as endpoint:
        client = a2a_sdk.A2ASdkClient(endpoint, timeout_s=10)
        with pytest.raises(AdapterError) as exc:
            await client.convert(request("EUR"))

    assert exc.value.kind is FailureKind.AUTHENTICATION
    # The URL distinguishes a privileged discovery endpoint from a privileged
    # message endpoint, which are different fixes.
    assert "agent-card.json" in str(exc.value)


# --------------------------------------------------------------------------
# Failure typing: a red cell is only evidence if it names its layer
# --------------------------------------------------------------------------


class _Stack(A2AQuoteClient):
    """A client whose only job is to raise what a vendor SDK would raise."""

    stack = "fake"

    def __init__(self, error: BaseException, **kwargs) -> None:
        super().__init__("http://127.0.0.1:9999", **kwargs)
        self._error = error

    async def _send(self, prompt: str) -> str:
        raise self._error


def wrapped_in_vendor_type(cause: BaseException) -> BaseException:
    """What a2a-sdk does: funnel every card-fetch failure through one type."""

    class AgentCardResolutionError(Exception):
        pass

    outer = AgentCardResolutionError("Network communication error fetching agent card")
    outer.__cause__ = cause
    return outer


async def kind_of(error: BaseException) -> FailureKind:
    with pytest.raises(AdapterError) as exc:
        await _Stack(error).convert(request("EUR"))
    return exc.value.kind


async def test_refused_connection_is_transport_not_protocol():
    """Found by running the coordinator against a mesh that was not up.

    Connection refused is the one unambiguous kind -- there was no server --
    and it was reported as `protocol`.
    """
    cause = httpx.ConnectError("All connection attempts failed")
    assert await kind_of(cause) is FailureKind.TRANSPORT
    assert await kind_of(wrapped_in_vendor_type(cause)) is FailureKind.TRANSPORT


async def test_missing_vendor_sdk_is_provider_not_protocol():
    """Found by building: an environment fault must not look like a finding."""
    cause = ModuleNotFoundError("No module named 'a2a'")
    assert await kind_of(cause) is FailureKind.PROVIDER
    assert await kind_of(wrapped_in_vendor_type(cause)) is FailureKind.PROVIDER


async def test_read_timeout_is_timeout_not_transport():
    """httpx.TimeoutException subclasses TransportError; order matters."""
    cause = httpx.ReadTimeout("timed out")
    assert await kind_of(cause) is FailureKind.TIMEOUT
    assert await kind_of(wrapped_in_vendor_type(cause)) is FailureKind.TIMEOUT


async def test_401_stays_authentication_through_the_wrapper():
    """The original regression, still fixed after generalising the walk."""
    cause = httpx.HTTPStatusError(
        "401",
        request=httpx.Request("GET", "http://x/.well-known/agent-card.json"),
        response=httpx.Response(401),
    )
    assert await kind_of(cause) is FailureKind.AUTHENTICATION
    assert await kind_of(wrapped_in_vendor_type(cause)) is FailureKind.AUTHENTICATION


async def test_a_genuine_protocol_error_is_still_protocol():
    """The classifier must not swallow the kind it exists to isolate."""

    class MalformedTaskError(Exception):
        pass

    assert await kind_of(MalformedTaskError("no artifacts, no history")) is FailureKind.PROTOCOL
