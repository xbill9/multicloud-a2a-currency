"""Cloud-free tests of the AWS-rooted legs.

The mirror of ``test_auth.py`` for a master running on AWS instead of GCP.
Same discipline: every provider is a stubbed transport, and the assertions are
about the things that actually break -- what went inside the signature, whether
a denial names the right layer, and whether a leg that used a secret can be
told apart from one that did not.

What these cannot assert is that Google's STS accepts any of it. Not one token
has been exchanged against a real endpoint; see ``docs/DEPLOYMENT_PLAN.md``
step 5.
"""

import json
import logging
from datetime import UTC, datetime, timedelta
from urllib.parse import unquote

import httpx
import pytest

from coordinator.auth import (
    AUTH_MODES,
    WorkloadIdentity,
    auth_mode,
    credentials_for,
    is_keyless,
)
from coordinator.aws_origin import (
    _TARGET_RESOURCE_HEADER,
    AwsWorkloadCredentials,
    AwsWorkloadSigV4Auth,
    EntraClientSecretAuth,
    GcpFederatedIdTokenAuth,
)
from coordinator.errors import AdapterError, FailureKind

POOL_PROVIDER = (
    "//iam.googleapis.com/projects/1234/locations/global/"
    "workloadIdentityPools/aws-pool/providers/aws-provider"
)
SERVICE_ACCOUNT = "currency-master@aisprint-491218.iam.gserviceaccount.com"


def transport(handler) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


def role_credentials(**overrides) -> AwsWorkloadCredentials:
    """An AwsWorkloadCredentials pre-loaded from a stubbed ECS endpoint."""
    payload = {
        "AccessKeyId": "ASIAEXAMPLE",
        "SecretAccessKey": "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        "Token": "session-token",
        "Expiration": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
    }
    payload.update(overrides)
    return AwsWorkloadCredentials(
        transport=transport(lambda request: httpx.Response(200, json=payload))
    )


@pytest.fixture(autouse=True)
def ecs_env(monkeypatch):
    """Every test here runs as though on an ECS task role.

    Autouse because ``AwsWorkloadCredentials`` reads the environment before it
    touches its transport -- a stubbed endpoint is not reachable at all unless
    the environment says an endpoint exists. Tests that care about resolution
    override this with ``monkeypatch`` themselves.
    """
    monkeypatch.setenv("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI", "/v2/credentials/abc")
    for name in ("AWS_CONTAINER_CREDENTIALS_FULL_URI", "AWS_ACCESS_KEY_ID"):
        monkeypatch.delenv(name, raising=False)


# --------------------------------------------------------------------------
# Resolving the role the master is running as
# --------------------------------------------------------------------------


async def test_ecs_relative_uri_is_resolved_against_the_link_local_host(monkeypatch):
    monkeypatch.setenv("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI", "/v2/credentials/abc")
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "AccessKeyId": "ASIA",
                "SecretAccessKey": "secret",
                "Token": "token",
                "Expiration": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            },
        )

    await AwsWorkloadCredentials(transport=transport(handler)).credentials()

    assert str(seen[0].url) == "http://169.254.170.2/v2/credentials/abc"


async def test_missing_role_credentials_says_imds_is_not_consulted(monkeypatch):
    """A silent IMDS fallback would pick up an instance profile nobody granted."""
    for name in (
        "AWS_CONTAINER_CREDENTIALS_FULL_URI",
        "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
    ):
        monkeypatch.delenv(name, raising=False)

    with pytest.raises(AdapterError) as exc:
        await AwsWorkloadCredentials().credentials()

    assert exc.value.kind is FailureKind.AUTHENTICATION
    assert "IMDS is not consulted" in str(exc.value)


async def test_long_lived_user_keys_are_warned_about(monkeypatch, caplog):
    monkeypatch.delenv("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI", raising=False)
    monkeypatch.delenv("AWS_CONTAINER_CREDENTIALS_FULL_URI", raising=False)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAUSERKEY")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret")
    monkeypatch.delenv("AWS_SESSION_TOKEN", raising=False)

    with caplog.at_level(logging.WARNING):
        await AwsWorkloadCredentials().credentials()

    assert "long-lived user keys" in caplog.text


# --------------------------------------------------------------------------
# AWS -> GCP: the subject token is a signed request we never send
# --------------------------------------------------------------------------


def sts_then_iam(record: list, *, sts=None, iam=None):
    """Route the two Google hops to separate stubs, recording both."""

    def handler(request: httpx.Request) -> httpx.Response:
        record.append(request)
        if "sts.googleapis.com" in str(request.url):
            return sts or httpx.Response(200, json={"access_token": "federated", "expires_in": 3600})
        if "iamcredentials.googleapis.com" in str(request.url):
            return iam or httpx.Response(200, json={"token": "id-token"})
        raise AssertionError(f"unexpected host: {request.url}")

    return transport(handler)


def auth_for(record: list, **kwargs) -> GcpFederatedIdTokenAuth:
    return GcpFederatedIdTokenAuth(
        audience="https://currency-gcp.example.run.app",
        pool_provider=POOL_PROVIDER,
        service_account=SERVICE_ACCOUNT,
        region="us-east-1",
        credentials=role_credentials(),
        transport=sts_then_iam(record, **kwargs),
    )


async def apply(auth: httpx.Auth) -> httpx.Request:
    request = httpx.Request("POST", "https://currency-gcp.example.run.app/message:send")
    flow = auth.async_auth_flow(request)
    signed = await flow.__anext__()
    await flow.aclose()
    return signed


async def test_target_resource_header_is_inside_the_signature():
    """Google rejects the exchange if this header was present but unsigned.

    The failure names neither the header nor the signature, so asserting it
    here is the only cheap place to catch it.
    """
    seen: list[httpx.Request] = []
    await apply(auth_for(seen))

    exchange = next(r for r in seen if "sts.googleapis.com" in str(r.url))
    subject = json.loads(unquote(dict(_form(exchange))["subject_token"]))
    headers = {h["key"].lower(): h["value"] for h in subject["headers"]}

    assert headers[_TARGET_RESOURCE_HEADER] == POOL_PROVIDER
    assert _TARGET_RESOURCE_HEADER in headers["authorization"].split("SignedHeaders=")[1]


async def test_empty_session_token_is_omitted_rather_than_signed_empty():
    """Long-lived keys carry no session token.

    Signing ``x-amz-security-token: ""`` is faithful and rejected, and AWS
    complains about the signature rather than about the token -- so the header
    must be absent, not empty.
    """
    seen: list[httpx.Request] = []
    auth = GcpFederatedIdTokenAuth(
        audience="https://currency-gcp.example.run.app",
        pool_provider=POOL_PROVIDER,
        service_account=SERVICE_ACCOUNT,
        region="us-east-1",
        credentials=role_credentials(Token=""),
        transport=sts_then_iam(seen),
    )
    await apply(auth)

    exchange = next(r for r in seen if "sts.googleapis.com" in str(r.url))
    subject = json.loads(unquote(dict(_form(exchange))["subject_token"]))
    headers = {h["key"].lower() for h in subject["headers"]}
    authorization = next(
        h["value"] for h in subject["headers"] if h["key"].lower() == "authorization"
    )

    assert "x-amz-security-token" not in headers
    assert "x-amz-security-token" not in authorization


async def test_subject_token_is_a_get_caller_identity_that_was_never_sent():
    seen: list[httpx.Request] = []
    await apply(auth_for(seen))

    assert not any("amazonaws.com" in str(r.url) for r in seen), (
        "the GetCallerIdentity request is the credential; sending it defeats the point"
    )

    exchange = next(r for r in seen if "sts.googleapis.com" in str(r.url))
    subject = json.loads(unquote(dict(_form(exchange))["subject_token"]))
    assert "Action=GetCallerIdentity" in subject["url"]
    assert subject["method"] == "POST"


async def test_exchange_uses_rfc_8693_token_exchange_grant():
    seen: list[httpx.Request] = []
    await apply(auth_for(seen))

    form = dict(_form(next(r for r in seen if "sts.googleapis.com" in str(r.url))))
    assert form["grant_type"] == "urn:ietf:params:oauth:grant-type:token-exchange"
    assert form["subject_token_type"] == "urn:ietf:params:aws:token-type:aws4_request"
    assert form["audience"] == POOL_PROVIDER


async def test_impersonation_requests_an_id_token_for_the_service_url():
    """Cloud Run validates an ID token whose audience is its own URL.

    The STS exchange yields an *access* token, so skipping this second hop
    produces a credential that is valid and rejected.
    """
    seen: list[httpx.Request] = []
    signed = await apply(auth_for(seen))

    impersonation = next(r for r in seen if "iamcredentials" in str(r.url))
    assert SERVICE_ACCOUNT in str(impersonation.url)
    assert impersonation.headers["Authorization"] == "Bearer federated"
    assert json.loads(impersonation.content)["audience"] == "https://currency-gcp.example.run.app"
    assert signed.headers["Authorization"] == "Bearer id-token"


async def test_id_token_is_cached_across_calls():
    seen: list[httpx.Request] = []
    auth = auth_for(seen)

    await apply(auth)
    await apply(auth)

    assert len([r for r in seen if "iamcredentials" in str(r.url)]) == 1


# --------------------------------------------------------------------------
# Denials must name the layer that failed
# --------------------------------------------------------------------------


async def test_permission_denied_points_at_the_attribute_condition():
    seen: list[httpx.Request] = []
    auth = auth_for(
        seen,
        sts=httpx.Response(
            403,
            json={
                "error": "permission_denied",
                "error_description": "The given credential is rejected by the attribute condition.",
            },
        ),
    )

    with pytest.raises(AdapterError) as exc:
        await apply(auth)

    message = str(exc.value)
    assert exc.value.kind is FailureKind.AUTHENTICATION
    assert "attribute.aws_role" in message
    # The assumed-role ARN is not the role ARN, and that difference is the bug.
    assert "not the same string as the role ARN" in message


async def test_invalid_grant_points_at_the_provider_setup():
    seen: list[httpx.Request] = []
    auth = auth_for(seen, sts=httpx.Response(400, json={"error": "invalid_grant"}))

    with pytest.raises(AdapterError) as exc:
        await apply(auth)

    assert "inside the signature rather than merely present" in str(exc.value)


async def test_impersonation_403_says_it_is_not_the_pool():
    """The most misleading denial in this leg: STS already succeeded."""
    seen: list[httpx.Request] = []
    auth = auth_for(
        seen,
        iam=httpx.Response(403, json={"error": {"message": "Permission denied on resource."}}),
    )

    with pytest.raises(AdapterError) as exc:
        await apply(auth)

    message = str(exc.value)
    assert "roles/iam.serviceAccountTokenCreator" in message
    assert "not about the workload identity pool" in message


async def test_google_sts_body_is_logged_whole_on_failure(caplog):
    seen: list[httpx.Request] = []
    auth = auth_for(seen, sts=httpx.Response(400, json={"error": "invalid_request", "x": "detail"}))

    with caplog.at_level(logging.ERROR), pytest.raises(AdapterError):
        await apply(auth)

    # Whole and unparsed: the one line naming the condition that did not match
    # is the line truncation always eats.
    assert '"x":"detail"' in caplog.text
    assert "POST https://sts.googleapis.com/v1/token" in caplog.text


# --------------------------------------------------------------------------
# AWS -> Azure: the leg that is not keyless
# --------------------------------------------------------------------------


def entra_auth(response: httpx.Response | None = None) -> EntraClientSecretAuth:
    return EntraClientSecretAuth(
        tenant_id="tenant",
        client_id="client",
        client_secret="shhh",
        scope="client/.default",
        transport=transport(
            lambda request: response
            or httpx.Response(200, json={"access_token": "azure-token", "expires_in": 3600})
        ),
    )


async def test_client_secret_leg_warns_that_it_is_not_keyless(caplog):
    with caplog.at_level(logging.WARNING):
        entra_auth()

    assert "NOT" in caplog.text and "keyless" in caplog.text


async def test_client_secret_leg_reports_a_distinct_mode():
    """entra-client-secret must never be summarised as entra-fic."""
    auth = entra_auth()

    assert auth_mode(auth) == "entra-client-secret"
    assert not is_keyless(auth_mode(auth))
    assert is_keyless("entra-fic")


async def test_client_secret_leg_sends_client_credentials():
    auth = entra_auth()
    request = await apply(auth)

    assert request.headers["Authorization"] == "Bearer azure-token"


async def test_entra_failure_surfaces_the_aadsts_code():
    auth = entra_auth(
        httpx.Response(
            401,
            json={
                "error": "invalid_client",
                "error_description": "AADSTS7000215: Invalid client secret provided.",
            },
        )
    )

    with pytest.raises(AdapterError) as exc:
        await apply(auth)

    assert "AADSTS7000215" in str(exc.value)


# --------------------------------------------------------------------------
# The registry dispatches on mode, whichever cloud the master is in
# --------------------------------------------------------------------------


async def test_registry_builds_the_aws_rooted_gcp_leg(monkeypatch, ecs_env):
    monkeypatch.setenv("GCP_A2A_AUTH", "gcp-wif-aws")
    monkeypatch.setenv("GCP_A2A_POOL_PROVIDER", POOL_PROVIDER)
    monkeypatch.setenv("GCP_A2A_SERVICE_ACCOUNT", SERVICE_ACCOUNT)
    monkeypatch.setenv("GCP_A2A_REGION", "us-east-1")

    auth = credentials_for("gcp", "https://currency-gcp.example.run.app")

    assert auth_mode(auth) == "gcp-wif-aws"
    assert is_keyless("gcp-wif-aws")


async def test_registry_requires_the_pool_provider(monkeypatch, ecs_env):
    monkeypatch.setenv("GCP_A2A_AUTH", "gcp-wif-aws")
    monkeypatch.delenv("GCP_A2A_POOL_PROVIDER", raising=False)
    monkeypatch.setenv("GCP_A2A_SERVICE_ACCOUNT", SERVICE_ACCOUNT)
    monkeypatch.setenv("GCP_A2A_REGION", "us-east-1")

    with pytest.raises(AdapterError) as exc:
        credentials_for("gcp", "https://currency-gcp.example.run.app")

    assert exc.value.kind is FailureKind.VALIDATION
    assert "GCP_A2A_POOL_PROVIDER" in str(exc.value)


async def test_registry_requires_the_client_secret(monkeypatch):
    monkeypatch.setenv("AZURE_A2A_AUTH", "entra-client-secret")
    monkeypatch.setenv("AZURE_A2A_TENANT_ID", "tenant")
    monkeypatch.setenv("AZURE_A2A_CLIENT_ID", "client")
    monkeypatch.delenv("AZURE_A2A_CLIENT_SECRET", raising=False)

    with pytest.raises(AdapterError) as exc:
        credentials_for("azure", "https://azure.example.com")

    assert "AZURE_A2A_CLIENT_SECRET" in str(exc.value)


def test_every_mode_is_classified_as_keyless_or_not():
    """A new mode must be an explicit decision, not a default."""
    for mode in AUTH_MODES:
        assert isinstance(is_keyless(mode), bool)
    assert set(AUTH_MODES) - {"entra-client-secret"} == {
        m for m in AUTH_MODES if is_keyless(m)
    }


# --------------------------------------------------------------------------
# AgentCore's session header, which is auth-adjacent and mandatory
# --------------------------------------------------------------------------


def sigv4_auth(**kwargs) -> httpx.Auth:
    from coordinator.auth import AwsSigV4Auth

    sts_xml = (
        '<AssumeRoleWithWebIdentityResponse xmlns="https://sts.amazonaws.com/doc/2011-06-15/">'
        "<AssumeRoleWithWebIdentityResult><Credentials>"
        "<AccessKeyId>ASIA</AccessKeyId><SecretAccessKey>secret</SecretAccessKey>"
        "<SessionToken>token</SessionToken>"
        f"<Expiration>{(datetime.now(UTC) + timedelta(hours=1)).isoformat()}</Expiration>"
        "</Credentials></AssumeRoleWithWebIdentityResult></AssumeRoleWithWebIdentityResponse>"
    )
    return AwsSigV4Auth(
        role_arn="arn:aws:iam::1234:role/federated",
        region="us-west-2",
        audience="sts.amazonaws.com",
        identity=WorkloadIdentity(
            transport=transport(lambda r: httpx.Response(200, text="header.e30.sig"))
        ),
        transport=transport(lambda r: httpx.Response(200, text=sts_xml)),
        **kwargs,
    )


async def test_agentcore_session_header_is_signed_not_merely_sent():
    """An unsigned x-amzn-* header can be stripped or swapped in transit.

    AgentCore requires this header on every request including the card fetch,
    so it belongs inside the signature rather than beside it.
    """
    from coordinator.auth import AGENTCORE_SESSION_HEADER

    session = "s" * 36
    auth = sigv4_auth(extra_headers={AGENTCORE_SESSION_HEADER: session})
    signed = await apply(auth)

    assert signed.headers[AGENTCORE_SESSION_HEADER] == session
    assert AGENTCORE_SESSION_HEADER.lower() in signed.headers["Authorization"]


async def test_agentcore_session_id_must_be_long_enough(monkeypatch):
    """AgentCore rejects IDs under 33 characters, and says so unhelpfully."""
    monkeypatch.setenv("AWS_A2A_AUTH", "aws-sigv4")
    monkeypatch.setenv("AWS_A2A_ROLE_ARN", "arn:aws:iam::1234:role/federated")
    monkeypatch.setenv("AWS_A2A_REGION", "us-west-2")
    monkeypatch.setenv("AWS_A2A_SESSION_ID", "too-short")

    with pytest.raises(AdapterError) as exc:
        credentials_for("aws", "https://bedrock-agentcore.us-west-2.amazonaws.com/runtimes/x/")

    assert exc.value.kind is FailureKind.VALIDATION
    assert "at least 33 characters" in str(exc.value)


async def test_session_header_only_added_for_agentcore(monkeypatch):
    """Signing for another service must not carry AgentCore's header along."""
    from coordinator.auth import AGENTCORE_SESSION_HEADER

    monkeypatch.setenv("AWS_A2A_AUTH", "aws-sigv4")
    monkeypatch.setenv("AWS_A2A_ROLE_ARN", "arn:aws:iam::1234:role/federated")
    monkeypatch.setenv("AWS_A2A_REGION", "us-west-2")
    monkeypatch.setenv("AWS_A2A_SIGNING_SERVICE", "lambda")
    monkeypatch.delenv("AWS_A2A_SESSION_ID", raising=False)

    auth = credentials_for("aws", "https://example.lambda-url.us-west-2.on.aws/")

    assert auth._extra_headers == {}
    assert AGENTCORE_SESSION_HEADER not in auth._extra_headers


def _form(request: httpx.Request) -> list[tuple[str, str]]:
    from urllib.parse import parse_qsl

    return parse_qsl(request.content.decode())


# --------------------------------------------------------------------------
# AWS -> AWS, the leg the seam was missing
# --------------------------------------------------------------------------


def _workload_env(monkeypatch) -> None:
    """A Lambda-style role, served through the environment.

    The container URIs are cleared deliberately: ``_resolve`` tries them first,
    mirroring the AWS SDKs' own precedence, so one left set by an earlier test
    silently wins over the keys set here and the failure surfaces 15s later as
    a connect timeout to 169.254.170.2.
    """
    monkeypatch.delenv("AWS_CONTAINER_CREDENTIALS_FULL_URI", raising=False)
    monkeypatch.delenv("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI", raising=False)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAWORKLOAD")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "workload-secret")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "workload-session-token")


@pytest.mark.asyncio
async def test_aws_rooted_sigv4_signs_with_the_runtimes_own_role(monkeypatch):
    """No exchange: the ambient role signs directly, unlike the GCP-rooted leg."""
    _workload_env(monkeypatch)
    auth = AwsWorkloadSigV4Auth(region="us-west-2")

    request = httpx.Request("POST", "https://bedrock-agentcore.us-west-2.amazonaws.com/x/")
    flow = auth.async_auth_flow(request)
    signed = await flow.__anext__()

    authorization = signed.headers["Authorization"]
    assert authorization.startswith("AWS4-HMAC-SHA256 Credential=AKIAWORKLOAD/")
    assert "/us-west-2/bedrock-agentcore/aws4_request" in authorization
    # The session token rides as a header, not inside the credential scope.
    assert signed.headers["x-amz-security-token"] == "workload-session-token"


@pytest.mark.asyncio
async def test_aws_rooted_sigv4_signs_the_agentcore_session_header(monkeypatch):
    """The header AgentCore requires must be inside the signature, not beside it."""
    _workload_env(monkeypatch)
    auth = AwsWorkloadSigV4Auth(
        region="us-west-2",
        extra_headers={"X-Amzn-Bedrock-AgentCore-Runtime-Session-Id": "s" * 40},
    )

    request = httpx.Request("POST", "https://bedrock-agentcore.us-west-2.amazonaws.com/x/")
    signed = await auth.async_auth_flow(request).__anext__()

    assert signed.headers["X-Amzn-Bedrock-AgentCore-Runtime-Session-Id"] == "s" * 40
    signed_headers = signed.headers["Authorization"].split("SignedHeaders=")[1].split(",")[0]
    assert "x-amzn-bedrock-agentcore-runtime-session-id" in signed_headers


@pytest.mark.asyncio
async def test_aws_rooted_sigv4_makes_no_network_call_before_signing(monkeypatch):
    """The whole point of this leg: two round trips from GCP, zero from AWS."""
    _workload_env(monkeypatch)

    def explode(*args, **kwargs):  # pragma: no cover - fails the test if reached
        raise AssertionError("this leg must not touch the network to sign")

    monkeypatch.setattr(httpx.AsyncClient, "send", explode)
    auth = AwsWorkloadSigV4Auth(region="us-west-2")
    request = httpx.Request("POST", "https://bedrock-agentcore.us-west-2.amazonaws.com/x/")

    signed = await auth.async_auth_flow(request).__anext__()
    assert "Authorization" in signed.headers


def test_aws_rooted_sigv4_is_registered_as_keyless_and_aws_rooted(monkeypatch):
    """A mode absent from the registry is a leg the master silently cannot make."""
    monkeypatch.setenv("AWS_A2A_AUTH", "aws-sigv4-workload")
    monkeypatch.setenv("AWS_A2A_REGION", "us-west-2")
    _workload_env(monkeypatch)

    auth = credentials_for("aws", "https://bedrock-agentcore.us-west-2.amazonaws.com/x/")

    assert auth_mode(auth) == "aws-sigv4-workload"
    assert is_keyless("aws-sigv4-workload")


def test_aws_rooted_sigv4_requires_its_region(monkeypatch):
    """Region is part of the credential scope; a wrong one denies on signature."""
    monkeypatch.setenv("AWS_A2A_AUTH", "aws-sigv4-workload")
    monkeypatch.delenv("AWS_A2A_REGION", raising=False)
    _workload_env(monkeypatch)

    with pytest.raises(AdapterError) as exc:
        credentials_for("aws", "https://bedrock-agentcore.us-west-2.amazonaws.com/x/")

    assert "AWS_A2A_REGION" in str(exc.value)
