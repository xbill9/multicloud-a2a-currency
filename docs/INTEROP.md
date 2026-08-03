# A2A interop findings

Every finding here came from a real call between two vendors' stacks, not from
reading specifications. Run `python -m matrix.runner` to reproduce.

## The matrix

Nine directed calls: three client SDKs against three natively-served agents.
Latencies are local, direct-brain (no model), and measure protocol overhead
only.

| client \ server | GCP (ADK `to_a2a`) | AWS (a2a-sdk routes) | Azure (AF `A2AExecutor`) |
|---|---|---|---|
| `a2a-sdk` 1.1.2 | ok 69ms | ok 9ms | ok 10ms \* |
| `agent-framework` `A2AAgent` | ok 31ms | ok 7ms | ok 8ms |
| `google-adk` `RemoteA2aAgent` | ok 864ms | ok 10ms | ok 11ms |

\* only after the fix in finding 2.

All nine cells pass — but two of them only after working around a defect, and
neither defect was visible from either vendor's own documentation or tests.

### The same matrix, hosted (2026-08-02)

The grid above is loopback. Run against all three *deployed* agents, from the
coordinator's Cloud Run job, with every server authenticated — `google-id-token`
to Cloud Run, `aws-sigv4` to AgentCore, `entra-fic` to Container Apps:

| client \ server | GCP (Cloud Run) | AWS (AgentCore) | Azure (Container Apps) |
|---|---|---|---|
| `a2a-sdk` | ok 1056ms | ok 1050ms | ok 443ms |
| `agent-framework` `A2AAgent` | ok 412ms | ok 885ms | ok 377ms |
| `google-adk` `RemoteA2aAgent` | **transport** | ok 833ms | ok 407ms |

**8/9.** Two executions, and the same cell fails in both: ADK's client against
the hosted ADK server, `cannot reach ... All connection attempts failed` — the
matrix classifying it as `transport` rather than as a generic failure, which is
the instrument working. That is finding 2 reproducing in a full hosted grid
rather than in a single column.

Warm numbers. The first execution measured the `a2a-sdk`→GCP cell at 6912ms
against 1056ms warm, so a cold Cloud Run container costs ~6× the whole call.

**The three columns did not have the same idle behaviour when this grid was
measured, and the Azure column is flattered by it.** Measured, not inferred:

| Agent | Scaled to zero *at measurement time*? | Setting |
|---|---|---|
| `currency-gcp` | **yes** | Cloud Run `minScale` unset → 0 |
| `currency-azure` | **no** | Container Apps `minReplicas: 1` |
| `currency_aws` | no min-replica knob | `idleRuntimeSessionTimeout: 900`, `maxLifetime: 28800` |

So Azure's consistent 377–522ms is partly a scaling setting: it was the only
one of the three that never slept. Read as "Container Apps is the fastest
stack" this table would be wrong, and the error would be invisible — every cell
is a real authenticated A2A call.

**`currency-azure` was set to `minReplicas: 0` on 2026-08-02, after these
numbers were taken.** The comparison is now equalised, and the consequence is
that **every Azure figure in this document is a warm-path number that will not
reproduce on a first call.** Expect a cold start there from now on, as on Cloud
Run, and do not read it as a regression — that is exactly the misreading the
GCP column already invites at 6912ms cold against 1056ms warm. The grid wants
re-running under the equalised setting before anything is published from it.

**AgentCore is ~0.8–1.1s here, not the 18.8–25.1s the predecessor series
measured against hosted agent runtimes** — and that is a confirmation of the
predecessor's own explanation, not a contradiction of it. The claim was that
the A2A leg tracks *the remote's model and runtime*, not the protocol. These
cells are `direct`-brain, so the model term is zero and what remains is the
runtime. Removing the model removes ~95% of the hosted-runtime latency, which
is a sharper statement of the original finding than the original run could make.

## Finding 1: a completed Task carries the answer in a different field per vendor

The headline result. Both ADK and Agent Framework return a `Task` in
`TASK_STATE_COMPLETED`, and both are spec-conformant. They disagree about
where the reply goes:

- **ADK** attaches it as an **artifact** (`task.artifacts[].parts[].text`).
- **Agent Framework's `A2AExecutor`** drives the full task lifecycle
  (`submit` → `start_work` → `complete`) and leaves the reply as a
  `ROLE_AGENT` message in **`task.history`**, with `artifacts` empty.

So the obvious client — read `task.artifacts`, which is what the two-cloud
version of this project shipped — works perfectly against Google and returns
an **empty string** against Microsoft. Not an error, not a timeout: a
successful call with no content, which then fails downstream as a parse error
pointing at the wrong layer.

`clients/a2a_sdk.py::_task_texts` reads artifacts, `status.message`, and
agent-role history entries, in that order.

The lesson generalizes past currency quotes: **"the call succeeded" and "you
received the answer" are different claims in A2A**, and a client written
against one vendor's server will pass its own tests while silently dropping
another vendor's replies.

## Finding 2: ADK's `to_a2a()` advertises its bind address

`to_a2a(agent, host, port)` writes `host:port` straight into the agent card's
`supportedInterfaces[].url`. On Cloud Run the process binds `0.0.0.0:8080`, so
the deployed card advertises an address no client can route to. The live
Cloud Run agent from the earlier two-cloud work still shows it:

```console
$ curl -s https://currency-adk-a2a-...run.app/.well-known/agent-card.json
{"supportedInterfaces":[{"url":"http://127.0.0.1:8080","protocolBinding":"JSONRPC"}], ...}
```

Clients that route by card URL — including the `a2a-sdk` reference client —
are unreachable against it without rewriting the interfaces after resolution
(`clients/a2a_sdk.py`). The AWS and Azure agents here take a `PUBLIC_URL`
environment variable and advertise that instead, which is the behaviour ADK is
missing rather than anything clever.

This does **not** reproduce on a local mesh, where bind address and dial
address coincide. It needs a deployment, or a deliberate mismatch, which is
why it survived into production in the first place.

### Confirmed on this repo's own deployment (2026-07-31)

The GCP agent is now on Cloud Run, and it reproduces exactly:

```console
$ curl -sH "Authorization: Bearer $(gcloud auth print-identity-token)" \
    https://currency-gcp-...run.app/.well-known/agent-card.json
{"url": null,
 "additionalInterfaces": [{"url": "http://0.0.0.0:8080", "protocolBinding": "JSONRPC", ...}]}
```

A public HTTPS endpoint advertising unroutable plaintext `http://0.0.0.0:8080`.
Hosted it is strictly worse than the two-cloud sighting above: `127.0.0.1` at
least resolves, and the scheme downgrade is new.

**Which clients survive it is the opposite of what finding 3 predicts.** Same
deployed server, one matrix column:

| client | local | deployed |
|---|---|---|
| `a2a-sdk` | ok 69ms | **ok 1027ms** — rewrites the interfaces after resolution |
| `agent-framework` `A2AAgent` | ok 31ms | **ok 424ms** — never routes by card, so the bad card is inert |
| `google-adk` `RemoteA2aAgent` | ok 864ms | **fails** — routes by card, dials `0.0.0.0:8080` |

`agent-framework` cannot *express* the workaround (finding 3) and does not need
it, because it dials the URL it was constructed with. The stack that fails is
**ADK's own client against ADK's own server** — `to_a2a()` writes the bind
address and `RemoteA2aAgent` honours it, so the one pairing that is entirely
one vendor's code is the one that cannot complete a hop. Both halves ship
green in Google's own tests, because locally the two addresses coincide.

## Finding 5: ADK's client masks the connection error with an `AttributeError`

Chased down from finding 2's deployed failure. Having dialled `0.0.0.0:8080`
and failed, `RemoteA2aAgent` does not report that:

```
google-adk -> gcp: A2A protocol failure from https://currency-gcp-...run.app:
  AttributeError: 'A2AClientError' object has no attribute 'status_code'
```

The error handler assumes any `A2AClientError` carries `.status_code`, which a
transport-layer failure does not. So the reported error names neither the
address it could not reach nor the reason — the actual cause (`All connection
attempts failed`) only appears on a separate log line, and the exception that
propagates is from the error handler, not the error.

Two defects compounding is what makes this expensive: the first sends the
client to an unroutable address, and the second removes the evidence of where
it went. A reader of the exception alone would look for a protocol mismatch.

This is the general form of the trap this project keeps hitting — **an error
that is reported at the wrong layer costs more than the failure it describes**.
See also the 401 misfiled as a protocol failure under "found by deploying"
below.

## Finding 3: the three client SDKs are not the same kind of object

Ergonomics, not correctness, but it shapes what you can fix:

- **`agent-framework` `A2AAgent`** — `A2AAgent(name, url)`, `await .run(prompt)`,
  read `.text`. Two lines. Card resolution and transport selection are
  internal, which also means **there is no seam to patch when a server
  advertises a bad card** — this stack cannot express the finding-2 workaround.
- **`a2a-sdk`** — resolve the card, mutate it, build a client, iterate typed
  protobuf chunks, close it. Verbose, and the only stack low-level enough to
  work around both findings above.
- **`google-adk` `RemoteA2aAgent`** — a `BaseAgent` meant to sit inside an
  agent tree. Using it as a plain client means standing up a `Runner`, an
  `InMemorySessionService`, and a session per request. It is also ~30x slower
  than the other two against the same server (864ms vs 31ms/69ms), and still
  emits `[EXPERIMENTAL]` warnings on every call.

## Finding 4: `google-adk` 2.4.0 cannot serve A2A v1.0 — **resolved upstream**

`google-adk` 2.4.0 imports `a2a.server.apps.A2AStarletteApplication`, which
`a2a-sdk` 1.x removed. Installing current `a2a-sdk` alongside it produces a
`ModuleNotFoundError` at import of `to_a2a`.

**Retested 2026-08-02 and it no longer reproduces.** On `google-adk` 2.6.1 with
`a2a-sdk` 1.1.2, `to_a2a` imports and builds a serving app; the 84-test suite
passes. All pins are removed — `pyproject.toml`, both Dockerfiles and the README
now install latest.

Two corrections worth carrying, because the original write-up over-generalised
from one measurement:

- **`a2a-sdk==1.1.2` was never a real pin.** 1.1.2 is simply the current latest
  release, so the pin was redundant rather than load-bearing. Only the
  `google-adk` version was doing any work.
- **"Latest of each is not yet a safe assumption" was a claim about a date, not
  a property of the ecosystem.** It read as a standing warning and became one,
  which is how a pin outlives the defect that justified it. The durable version
  of this finding is narrower: *during a protocol major-version transition, a
  framework and the SDK it wraps can disagree for a release or two* — which is
  an argument for retesting, not for pinning.

The `[EXPERIMENTAL]` warnings on every A2A call (finding 3) still appear on
2.6.1.

## Found by deploying, not by testing

Both of these were caught within minutes of the first authenticated Cloud Run
call, by code that had a green 69-test suite. Neither was reachable locally.

**A 401 classified as a protocol failure.** `a2a-sdk` wraps the card fetch's
`httpx.HTTPStatusError` in its own `AgentCardResolutionError`, exposing the
original only as `__cause__`. `clients/base.py` caught the httpx type directly,
so a genuine auth denial was filed as `protocol` — the matrix pointing at the
wrong layer, which is the most expensive wrong answer this instrument can give.
Fixed by walking the exception chain; the message now names the failing URL,
because a 401 on `/.well-known/agent-card.json` (discovery is privileged) is a
different fix from a 401 on the message endpoint.

**A totally failed run exiting 0.** `MeshRun.succeeded` was `bool(results)`,
and there is always one result envelope per requested target whether or not
anything filled it. Harmless while it only drove a CLI exit code on a laptop.
Wrong the moment a Cloud Run job's exit status became the health signal: the
run where every participant 401'd reported green.

## Found by building: a missing dependency reported as a protocol failure

Surfaced 2026-08-02 while adding the AWS-rooted auth legs, on a checkout where
`a2a-sdk` was not yet installed.

`test_clients.py` guarded its `a2a-sdk` test with
`pytest.importorskip("clients.a2a_sdk")` — the *wrapper*, not the vendor module.
`clients/a2a_sdk.py` imports `a2a` lazily inside its call path, so the wrapper
imports cleanly with the vendor SDK absent, the guard passes, and the test runs.
The `ModuleNotFoundError` then reaches the adapter boundary in
`clients/base.py`, whose `except Exception` files everything it does not
recognise as `protocol`:

```
AdapterError("A2A protocol failure from http://127.0.0.1:34031:
              ModuleNotFoundError: No module named 'a2a'")
```

**An environment problem wearing an interop problem's clothes.** It is the same
defect as the 401-misfiled-as-protocol above, from a different direction: a
broad handler at the adapter boundary converting anything unrecognised into the
one classification that means "the other vendor's stack is at fault."

That matters more here than a broken skip-guard normally would, because this is
the instrument the whole 3×3 matrix rests on. A red cell is only evidence if the
layer it names is real, and this failure mode makes *the runner's own missing
dependency* indistinguishable from a genuine protocol break — while looking
exactly like a finding.

Fixed by guarding on `a2a` itself.

**A third instance, same afternoon.** Running the coordinator against a mesh
that had not started reported:

```
gcp failure: protocol: A2A protocol failure from http://127.0.0.1:10001:
  AgentCardResolutionError: Network communication error fetching agent card
  ... All connection attempts failed
```

Connection refused is `transport`. It is the one failure kind that is
unambiguous — there was no server — and it is filed as `protocol` too.

So `clients/base.py` named `protocol` for at least three causes that are not
protocol failures: a 401 (fixed), a missing dependency, and a refused
connection. **The instrument had four failure kinds and effectively used one.**
`AgentCardResolutionError` is the common thread: `a2a-sdk` wraps every card-fetch
failure in it regardless of cause, and only the `__cause__` says which.

**Fixed 2026-08-02.** The chain walk that was added for the 401 only looked for
`httpx.HTTPStatusError`, so every other wrapped cause fell through to the
`except Exception` arm. It is now a general classifier — status → auth or
transport, `httpx.TimeoutException` → timeout, `TransportError`/`OSError` →
transport, `ImportError` → provider — applied to the whole `__cause__` chain,
with `protocol` reached only when nothing else matches. Confirmed against the
real failure rather than a synthetic one:

```
before: gcp failure: protocol:  A2A protocol failure ... All connection attempts failed
after:  gcp failure: transport: cannot reach A2A endpoint http://127.0.0.1:10001
```

Two design notes worth keeping. `httpx.TimeoutException` subclasses
`TransportError`, so **order matters** — checked first, or every timeout is
reported as a transport failure. And `ImportError` maps to `provider` rather
than `transport` deliberately: a missing SDK is *this process's* fault, and
filing it against the remote is how an environment fault becomes a fake
interop finding.

Worth stating plainly because the matrix's whole value proposition is that a
red cell names its layer. Nine green cells said nothing about that.

### A fourth: `llm` mode needs an undeclared `botocore[crt]`

Found the same day, moving the stack to latest and unpinned. The AWS agent's
`llm` brain fails at construction on a clean install:

```
botocore.exceptions.MissingDependencyException: Using the login credential
provider requires an additional dependency. You will need to pip install
"botocore[crt]" before proceeding.
```

Strands' `BedrockModel` resolves credentials through botocore's login provider,
which needs the CRT extra — and **neither `strands-agents` nor
`bedrock-agentcore` declares it**. Added to this repo's `aws` extra with a
comment, because it reads like an optional performance extra and is not.

This one is only reachable if you exercise `llm` mode, which nothing here had
done — the README's "implemented but exercised for none of the three clouds"
was carrying more risk than it sounded like.

## Found by deploying to AgentCore (2026-08-02)

The AWS agent is now deployed: `agents/aws/server.py` unmodified, on Bedrock
AgentCore Runtime with `serverProtocol=A2A`, SigV4 inbound, status `READY`.
`./infra/deploy_aws.sh`. Negative controls pass — **403 unsigned** on both the
invocations path and the agent card.

Three defects surfaced within minutes of the first real call, none of them
reachable locally, all against a suite that was green.

### Finding 6: AgentCore strips the `A2A-Version` header

The headline. A correctly signed call to the deployed runtime returns HTTP 200
carrying a JSON-RPC error:

```json
{"error": {"code": -32009,
           "message": "A2A version '0.3' is not supported by this handler. Expected version '1.0'.",
           "data": [{"reason": "VERSION_NOT_SUPPORTED", "domain": "a2a-protocol.org"}]}}
```

The server defaults a **missing** `A2A-Version` header to 0.3. Sending
`A2A-Version: 1.0` explicitly changes nothing — the same 0.3 error comes back,
proving the header does not survive the platform. AgentCore documents its A2A
support as "acting as a transparent proxy layer"; on this header it is not
transparent.

Verified from both sides so the finding cannot be blamed on our signer: an
identical request signed by **botocore** produces the identical result.

**Worked around, not fixed.** Since the platform cannot carry the header, the
server has to assume it: `DefaultA2AVersionMiddleware` in `agents/serving.py`
injects `A2A-Version` when absent, enabled by `A2A_DEFAULT_VERSION=1.0` in
`infra/Dockerfile.aws`. It only fills in a *missing* header, so a client that
genuinely negotiates another version still wins, and it is off by default —
asserting a version on every deployment would hide exactly this class of bug.
With it in place the GCP→AWS leg completes.

**This is the predicted third version-skew mechanism, reproducing on a new
platform.** `docs/ARTICLE_PLAN.md` listed it before this deployment existed:
*"a proxy silently stripping the `A2A-Version` header, where the server then
defaults a missing header to v0.3, making a transport bug look like an old
client."* That is exactly what it does — the error accuses the caller of
speaking an old protocol version, and the caller sent the right one.

### Finding 7: AWS's own A2A example is v0.3

AgentCore's A2A documentation invokes with `"method": "message/send"`. A current
`a2a-sdk` server answers `-32601 Method not found`, because A2A v1.0 renamed it
to `SendMessage`. Two further shape changes in the same example: `role` is
`ROLE_USER`, not `user`, and parts are `{"text": ...}` without the v0.3 `kind`
discriminator.

So the documented example cannot work against a v1.0 server, and each mismatch
reports a *different* error at a *different* layer — method not found, then
invalid params naming the wrong field, then the version error above. Three
rounds to discover the docs are a version behind.

### Finding 8: discovery is a separate IAM action from invocation

`bedrock-agentcore:GetAgentCard` is not `bedrock-agentcore:InvokeAgentRuntime`.
Grant only the invoke and you get an agent you may call but may not discover —
and since every A2A client resolves the card before sending anything, the call
never happens. The denial is a bare 403 on a URL under `/invocations/`, so it
reads as the invoke being refused:

```
User: arn:aws:sts::...:assumed-role/currency-aws-federated/currency-mesh-coordinator
is not authorized to perform: bedrock-agentcore:GetAgentCard on resource: ...
because no identity-based policy allows the bedrock-agentcore:GetAgentCard action
```

**The predecessor series diagnosed this as resource scoping and concluded only
`Resource: "*"` worked.** That was wrong. Widening to `"*"` still fails, because
the missing thing is the *action*; scoping to `runtime/<id>` and
`runtime/<id>/*` works once `GetAgentCard` is present. Nothing here ships with
a wildcard resource.

It cost a rebuild to see, because the 403 *body* was being discarded —
`clients/base.py` reported the status and URL but not the provider's own words,
which name the action outright. The repo's own rule, applied one boundary too
narrowly: it was being followed at the identity provider and not at the
resource server.

This is the sharpest instance yet of the theme: **"discovery is privileged" is
not a metaphor.** On Cloud Run the card is behind the same IAM check as the
service; on AgentCore it is behind a *different permission* than the agent.

### Finding 9: our SigV4 signer did not double-encode the path

Ours, not a vendor's, and only a deployed call could find it. SigV4 requires
each path segment to be URI-encoded **twice** for every service except S3.
`httpx`'s `url.path` is percent-*decoded*, so encoding it once merely
reproduces the raw path.

Invisible on `/health` or `/message:send`. Fatal on AgentCore, whose
invocations URL embeds a percent-encoded ARN: the colons must reach the
canonical request as `%253A`, and ours sent `%3A`. The denial was

```
403 The request signature we calculated does not match the signature you provided.
```

which names the signature and not the path, and is identical to the message you
get from a wrong secret key. Fixed in `coordinator/auth.py` by signing from
`raw_path`; `tests/test_auth.py` now differentially compares our canonical path
against botocore's, skipping when botocore is absent so it never becomes a
dependency.

The general form, for the third time in this repo: **the layer an error names
is not the layer that is wrong.**

## Finding 10: the card gate is a per-platform accident, not a property of managed runtimes

Measured 2026-08-02, one unauthenticated `curl` per deployed agent — the probe
open question 4 asked for. The three platforms do three different things:

| Agent | Host | `/health`, no credential | agent card, no credential |
|---|---|---|---|
| `currency-gcp` | Cloud Run | **403** | **403** |
| `currency_aws` | AgentCore Runtime | **403** on `POST /invocations/` | **403** `{"message":"Missing Authentication Token"}` |
| `currency-azure` | Container Apps | **200** → **401** once enforced | **200** → **401**; the card still advertises no `securitySchemes` |

On AgentCore that 403 is the *unsigned* rejection, which is not the same denial
as finding 8: a request with no SigV4 at all never reaches authorization, while
a correctly signed one missing `bedrock-agentcore:GetAgentCard` is refused by
IAM with the action named in the body. Both print 403. Only the second one tells
you what to grant, and only if you log the body.

**This narrows the bootstrap finding.** "Discovery is privileged" was written
from Cloud Run, where the IAM check precedes application routing and its
granularity is the whole service, so A2A's designed bootstrap — fetch the public
card, read its `securitySchemes`, then authenticate — cannot be expressed.
AgentCore gates the card too, but by a *different permission* than the agent,
which is a third behaviour again. Container Apps gates nothing: default external
ingress serves both the health endpoint and the card to anyone.

So the claim that managed runtimes generally enforce at the service rather than
the path was an inference from one platform, and it does not survive contact
with the other two. The durable version is narrower and more useful: **A2A
specifies a bootstrap that assumes a public card, and each platform's auth
granularity decides independently whether that assumption holds.** Cloud Run
makes it impossible, AgentCore makes it a separate grant, Container Apps makes
it free. Nothing in A2A tells you which you are on.

### The consequence for this mesh: the Azure leg's credential is not enforced

The three-cloud run reports `azure (entra-fic)`, and the Entra half of that is
real. Verified three ways rather than read off the label: the federated
credential exists on the app registration with
`issuer=https://accounts.google.com`, `subject=101913873674028276612`,
`audience=api://AzureADTokenExchange`; that subject matches the coordinator
service account's numeric unique ID read back from
`gcloud iam service-accounts describe`; and `coordinator/auth.py:255` raises if
`login.microsoftonline.com` refuses, so the leg returning a quote in a run
executed for this write-up means the exchange succeeded against a real tenant.
That is what answers open question 3.

But the token arrived at an endpoint that did not check it. The card advertised
no `securitySchemes`, and both probes above returned 200. **The Azure leg proved
the credential can be minted, not that it is required** — an unauthenticated
fallback on that leg would look identical from the coordinator's side, because
the mode label describes what the client attached, not what the server demanded.

**Closed 2026-08-02, and verified in both directions.** Container Apps' built-in
auth is enabled on `currency-azure` with
`unauthenticatedClientAction: Return401`:

| control | result |
|---|---|
| unauthenticated card fetch | **401** |
| unauthenticated `/health` | **401** |
| federated coordinator, three consecutive runs | **3/3 clouds, agreed** |

So all three legs now deny an anonymous caller and admit the federated one, and
the mesh's keyless claim is measured on every leg rather than on two of three.

**Enforcement is free on the warm path.** The Azure leg measures 476–506ms with
validation on, against 468–486ms with it off — inside the run-to-run spread.
The one enforced run that looked expensive (808ms) was the first request after
the revision restart, not the sidecar. Worth stating because "we left it open
for latency" is the usual reason this gap exists, and here it would have bought
nothing.

**The configuration could not have been guessed, and the obvious guess was
wrong.** The token was measured first, from inside the Cloud Run job:

```
aud: ee963dfd-4765-4358-87dd-1ad42ed00192      (bare GUID -- no api:// prefix)
iss: https://sts.windows.net/40482c55-.../     (v1)
ver: 1.0
```

Container Apps' Microsoft provider defaults to the **v2** issuer
(`https://login.microsoftonline.com/{tenant}/v2.0`). Configured with that
default, validation fails and the leg breaks — a working mesh traded for a
misconfiguration, in the name of securing it. The app registration is why: no
`identifierUris`, no exposed scopes, and `requestedAccessTokenVersion: null`,
which yields v1 tokens whose audience is the bare client ID.

Two smaller traps in the same command. `az containerapp auth microsoft update`
rejects `--issuer` and `--tenant-id` together, so a v1 issuer must be given as
a full URI with no tenant flag. And the `containerapp` extension prints a
`WARNING:` line to **stdout**, so piping its "JSON" into a parser fails on line
1 — which reads exactly like the command having failed when it succeeded.

**Still audience-only, which this repo's own rule warns against.** The token
carries no `roles` claim, so what authorizes is "any token for this audience
from this tenant". It holds only because the app is both client and resource
and the FIC pins the GCP service account — weaker than the AWS side, which pins
`:sub` explicitly. An app role is the right fix.

`infra/deploy_azure.sh` says so in its own `verify` output. The plan's headline
did not carry the caveat, which is how a two-thirds result reads as a whole one.
The rule this repo already wrote for the opposite case — *a leg that silently
fell back to unauthenticated must not read as federated* — needs its mirror:
**a leg whose server enforces nothing must not read as authenticated.** The
evidence for an authenticated leg is the negative control, not the mode string.

## Finding 11: the credential seam had no AWS → AWS leg

Found 2026-08-03 by starting step 5, and not findable by reading the module —
`coordinator/aws_origin.py` is titled "the outbound legs of an AWS-rooted
master" and implements two of them, which reads as complete until you count the
agents. The registry had:

| root | → GCP | → AWS | → Azure |
|---|---|---|---|
| GCP (Cloud Run) | `google-id-token` | `aws-sigv4` | `entra-fic` |
| AWS | `gcp-wif-aws` | **nothing** | `entra-client-secret` |

So an AWS-rooted master could reach two of the three agents, and the gap sat on
the leg that ought to be easiest — AWS calling AWS.

**The cause is that the GCP-rooted signer hard-codes credential *acquisition*,
not just signing.** `AwsSigV4Auth` requires a `role_arn` and a Google
`WorkloadIdentity`, because from Cloud Run there is no AWS identity to start
from: it must mint an OIDC token and trade it through
`AssumeRoleWithWebIdentity` before it can sign anything. An AWS-rooted master
already *is* an AWS principal, so that entire preamble is not merely
unnecessary, it is impossible — there is no metadata server to mint from.

`AwsWorkloadSigV4Auth` adds the missing mode, `aws-sigv4-workload`. It reuses
`_sign_request`, so finding 9's canonical-path double-encoding is inherited
rather than reimplemented, and it resolves credentials through
`AwsWorkloadCredentials`, which already handled ECS and Lambda.

**The measurement this hands step 5 is better than the one that was planned.**
The same destination, from two roots: two network round trips from GCP and
**zero** from AWS — a local signature and nothing else. A test asserts that by
making `httpx.AsyncClient.send` raise, so a future change that reintroduces a
fetch fails loudly rather than quietly costing a round trip.

The general shape, for the fourth time here: **a seam looks complete when you
read what it implements and incomplete only when you count what it must
reach.** Two of three is exactly the shape that survives review.

### Found alongside: credential precedence beats explicit configuration

The first version of the new tests failed with a 15-second connect timeout to
`169.254.170.2`, because `AWS_CONTAINER_CREDENTIALS_RELATIVE_URI` was still set
from an earlier test in the same file. `_resolve` tries the container endpoints
before the environment keys — correctly, mirroring the AWS SDKs — so a stale
ECS variable silently outranks credentials set right next to it, and the denial
names an unreachable link-local address rather than the precedence rule.
Deployed, this is the failure mode where a task with a role attached ignores
the credentials you configured.

## What is deliberately not claimed

- Latencies in the nine-cell matrix are local and direct-brain. They measure
  protocol and framework overhead, not cloud-to-cloud network time, and not
  model time.
- The rate values agree trivially: every agent reads the same fixture table.
  That is the point — see the note on Frankfurter in the README. Numeric
  consensus is exercised by fault injection, not by hoping three models
  disagree.
- **All three agents are now deployed, but the matrix above is still local.**
  The deployed measurements live in `DEPLOYMENT_PLAN.md`; no hosted 3×3 grid
  has been run, so no cell *in this document* measures a cross-cloud hop. The
  GCP one is coordinator and agent both in GCP — an in-cloud hop.
- **Two of the three deployed legs are authenticated end to end**, GCP and AWS,
  each with a measured unauthenticated denial. The Azure leg is deployed and
  answering, with a real Entra exchange on the client side and no enforcement
  on the server side — see finding 10.
- The deployed latencies (424ms–1027ms) are a single execution each, cold, with
  no warm/cold distribution behind them.
