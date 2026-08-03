# Six-edge mesh plan

> **Status: parked. This is not the current work.**
>
> Current scope is deploying the AWS and Azure agents and writing the
> three-cloud fan-out result — `DEPLOYMENT_PLAN.md` steps 3.2–3.3, Article A in
> `ARTICLE_PLAN.md`. Everything below is downstream of those two deploys and
> needs no decision until they land.
>
> **This document is a bank, not a backlog.** It is written down so it can be
> forgotten.

Three native agents that can each call the other two: six directed edges, every
one of them cross-cloud, every agent simultaneously a server and a client.

Nothing in this document is a result. It is written *before* deployment on
purpose — the predicted breakages below are commitments, and the writeup's
value depends on them being on the record before anything is run. See
`CLAUDE.md`.

## What is actually new

The predecessor series already measured six directed edges between AgentCore,
Foundry, and ADK. So "six paths" is not the claim, and an article that leads
with it will be corrected by anyone who read the rollup.

The difference is *simultaneity*:

| | Predecessor | This |
|---|---|---|
| Edges | 6 | 6 |
| Repos | 6 | 1 |
| Auth paths | 3 bespoke, retrofitted per repo | 1 seam, 6 legs |
| Agent roles | each agent is caller **or** callee | each agent is **both** |
| Instrument | 6 separate experiments | one live mesh |

Six pairwise experiments do not tell you whether a runtime can serve and call
at the same time, whether its egress is restricted, or whether it can mint an
outbound credential while holding an inbound one. That is the question here.

Secondary but worth stating: **all six edges are cross-cloud.** GCP↔AWS,
GCP↔Azure, AWS↔Azure. No in-cloud hop pads the count, which is the caveat
currently attached to the one deployed leg (`docs/INTEROP.md`, "what is
deliberately not claimed").

## The instrument

The existing 3×3 varies the *client SDK* against three fixed servers. This one
varies the *calling runtime*, which is the variable that has never been tested:

```text
caller \ callee   gcp (ADK)      aws (Strands)   azure (AF)
gcp   (Cloud Run)     —              ?               ?
aws   (AgentCore)     ?              —               ?
azure (Foundry)       ?              ?               —
```

Six cells, diagonal excluded. Each cell is one real A2A call issued from inside
a running native agent to another running native agent. Failures are typed by
layer — `transport`, `protocol`, `timeout`, `authentication` — as
`matrix/runner.py` already does, because a red cell that does not name its layer
is the most expensive wrong answer this instrument can give.

Keep `direct` as the brain, for the same reason `docs/DEPLOYMENT_PLAN.md` gives:
a throttled model turns a red cell into an evening spent debugging A2A that is
not broken.

**Client selection.** Each agent calls using *its own vendor's* client, because
a native-to-native mesh is the thing being measured; three servers behind one
neutral client is what the existing matrix already covers. Keep `a2a-sdk` as a
control: when a cell fails, re-run it with the neutral client to separate "this
edge is broken" from "this SDK cannot express the workaround."

## Predicted breakages

Committed in advance. The writeup has a spine whether or not these hold; if
they all hold, the demo is a spectacle and there is no article.

1. **A runtime cannot mint an outbound credential.** Cloud Run is proven.
   AgentCore is `DEPLOYMENT_PLAN.md` open question 1 and unresolved; Foundry is
   unproven. Two of six edges originate from each. If AgentCore cannot mint,
   `aws→gcp` and `aws→azure` need a long-lived secret and the "zero secrets"
   property is scoped to the Cloud-Run-originated legs — which is a result, and
   the one worth publishing.

2. **Egress is restricted.** Managed agent runtimes commonly constrain outbound
   HTTP. Nobody has established whether AgentCore or Foundry will dial an
   arbitrary external endpoint at all. A dead cell here is worth more than a
   green one.

3. **Interop finding 2 fires at two new clients.** The deployed GCP card
   advertises `http://0.0.0.0:8080`. So `aws→gcp` and `azure→gcp` both meet the
   poisoned card. Per the deployed table in `docs/INTEROP.md`, survival depends
   entirely on whether the caller routes by card — which makes these two cells a
   *test* of the finding rather than a rediscovery of it. Predict per cell
   before running.

4. **Finding 5 compounds.** An error crossing one hop is already paraphrased
   once (`A2AClientError` → `AttributeError`, with the real cause on a separate
   log line). Across a mesh where the coordinator asks A which asks B, the
   coordinator reads a paraphrase of a paraphrase. Log at each boundary; the
   raised message is not an observable.

5. **The client does not fit inside the agent.** `RemoteA2aAgent` is a
   `BaseAgent` needing a `Runner`, an `InMemorySessionService`, and a session
   per request (finding 3). Nesting that inside an ADK agent already running
   under a Runner is unexamined. `A2AAgent` is two lines and has no seam — so
   the Azure agent structurally *cannot* work around item 3.

6. **Cooperation costs the properties fan-out gave for free.** If the demo
   routes a task through hops rather than fanning out:

   | Property | Fan-out (today) | Routed |
   |---|---|---|
   | Latency | ≈ max(legs) | **sum(legs)** |
   | Partial failure | degrades 3/3 → 2/3 | **breaks; no median** |
   | Auth legs | 1 per pair, all GCP-originated | **each agent holds the next credential** |
   | Error distance | 1 layer | **N layers** |

   Row 2 is an argument against this repo's own design: **median consensus is a
   property of fan-out, not of multi-agent.** In a route every hop is
   privileged, which reintroduces exactly the unrecoverable single failure that
   `CLAUDE.md` rejects in the primary/verifier topology. No amount of N-way
   anything recovers it.

   Row 1 is checkable now. The predecessor measured 18.8–25.1 s per
   hosted-runtime hop, so a three-hop route is **56–75 s** — against
   `coordinator/mesh.py:27`, which defaults `timeout_seconds=60`. **The current
   default will fail a hosted three-hop route in the upper half of that range.**
   Record whether it did.

## Seams to build before deploying

Same argument that put the auth seam in ahead of the first peer.

1. **Lift `coordinator/auth.py` into a shared module.** It is coordinator-only
   today and knows only GCP-originated modes. Agents must import it, and it
   needs AWS-originated and Azure-originated implementations behind the same
   `httpx.Auth` shape.

2. **Give each agent an outbound seam.** `agents/*/server.py` is server-only.
   Mirror `QuoteSource` so an agent can be constructed with peers it may call.
   `coordinator/participants.py` already says the right thing — a local tool and
   a remote agent are both named quote sources — so an agent holding
   participants is the same abstraction, not a new one.

3. **Record the auth mode per edge**, as `MeshRun.auth_modes` already does per
   leg. "Which of the six edges were keyless" is a claim the artifact must back
   on its own, and an edge that silently fell back to unauthenticated must not
   be mistakable for a federated one.

## The shared auth library: prior art

Searched 2026-08-02. **There is no unified open-source library that abstracts
keyless workload federation across all three clouds.** Published practice is to
compose `boto3` + `azure-identity` + `google-auth` per leg — which is precisely
what `coordinator/auth.py`'s docstring refuses to do, and the refusal is
defensible: making a coordinator carry three clouds' auth SDKs to reach three
clouds is the wrong trade.

**The standards are real but not uniform.** The *shape* is identical everywhere
— present an OIDC token, receive a short-lived credential — but the wire
protocol is three different things:

| Leg | Mechanism | Standard |
|---|---|---|
| → GCP | STS token exchange | **RFC 8693** (`grant_type=…:token-exchange`) |
| → Azure | Entra FIC client assertion | **RFC 7523** (`…:jwt-bearer`) |
| → AWS | `AssumeRoleWithWebIdentity` + SigV4 | **neither** — bespoke STS API |

Two of three are standards-based but *different* standards; the third is a
vendor API, and additionally signs the request body rather than sending a bearer
header. That asymmetry is the whole argument for `httpx.Auth` as the seam: it is
the only shape that spans both a header and a signature over the body.

**SPIFFE/SPIRE is the closest thing to prior art**, and its OIDC discovery
provider is exactly this architecture: SPIRE exposes an OIDC endpoint, and AWS
STS, Entra FIC, and GCP workload identity federation each federate to it as a
trusted issuer. One identity, three clouds, no static credentials. Two caveats
before adopting it here:

- It is **infrastructure, not a library** — a SPIRE server plus node attestation
  per workload. That is a heavy dependency for three serverless agents, and this
  repo's agents run on managed runtimes where the attestation story is unclear.
- It **reintroduces a central privileged component**. SPIRE becoming
  unavailable takes the whole mesh down. That is structurally the same objection
  `CLAUDE.md` raises against a primary/verifier topology, and it should be named
  rather than glossed if the article recommends SPIFFE.

### The bootstrap paradox: A2A's auth layer is not the layer that enforces it

This is the finding most worth publishing from the auth side, and it is not a
gap in the spec so much as a **layer mismatch** between what A2A specifies and
where managed runtimes actually enforce.

**What the spec designs.** A2A cards carry `securitySchemes` and `security` in
the OpenAPI 3 shape (API key, HTTP bearer, OAuth2, OIDC discovery, mTLS), and
the protocol has a deliberate two-tier discovery model: fetch the public card,
read the schemes it declares, obtain credentials out of band, then call
`GetExtendedAgentCard` (v1.0; `agent/getAuthenticatedExtendedCard` in v0.3, with
the flag moved to `capabilities.extendedAgentCard`) for the privileged detail.
The normative requirement is explicit:

> The client MUST authenticate the request using one of the schemes declared in
> the public `AgentCard.securitySchemes` and `AgentCard.security` fields.

So the public card **is** the bootstrap. The whole design depends on it being
reachable by a client that has no credentials yet.

**What the spec never says.** It does not normatively require the well-known
card to be served unauthenticated. It assumes it.

**What this deployment measured.** That assumption is false on Cloud Run. From
the negative controls in `DEPLOYMENT_PLAN.md`: with no token, the deployed agent
returned **403 on both `/health` and the agent card**. Both — because
`--no-allow-unauthenticated` is enforced by the platform's IAM check *before any
application routing exists*. The granularity is the whole service. There is no
configuration of a Cloud Run service that serves `/.well-known/agent-card.json`
publicly while protecting `/message:send`, because the component doing the
enforcing cannot see the path.

The same shape is expected — and must be verified, not assumed — on the other
two: AgentCore's `CUSTOM_JWT` gates the runtime, and Foundry's incoming A2A
accepts Entra for the endpoint. Neither is an application-layer, per-path check.

**Therefore:**

1. *You need credentials to fetch the card that tells you which credentials to
   use.* The spec's own bootstrap path is **not expressible** on any of the
   three platforms this project deploys to.
2. **`securitySchemes` is dead weight on a managed runtime.** It can never be
   read by a client that does not already know the answer, so it can never be
   the thing that tells you.
3. **The two-tier card design collapses to one tier.** The public/extended split
   exists to separate open discovery from privileged detail. If infrastructure
   gates everything, both tiers are privileged and the mechanism is paid for and
   unusable.
4. The out-of-band env config in `DEPLOYMENT_PLAN.md` is therefore **not a
   shortcut pending a better design** — it is the only expressible option. Say
   that rather than apologising for it.

**Why this belongs in the mesh article specifically.** Out-of-band bootstrap
scales as the edge count: N agents means N(N−1) directed edges, each needing a
credential configured with no in-protocol way to discover it — 6 config blocks
for three agents, 12 for four, spread across independently deployed runtimes.
The protocol's own remedy for that cost is precisely the thing
infrastructure-layer auth makes unreadable. **The bootstrap problem grows
quadratically while the fix stays unavailable**, which is why a pair does not
reveal it and a mesh does.

The general claim, stated carefully: A2A's security model appears designed for
an agent behind an application server whose routing you control. It does not
survive contact with managed serverless hosting — which is where agents are
actually deployed.

### You cannot remove the bootstrap, only reduce its cardinality

The paradox above has no clean escape, and it is important to say why: **every
trust system has an anchor obtained out of band.** That is not an A2A defect,
it is what bootstrapping trust means. The only question A2A gets to answer is
*how many* out-of-band facts you need, and it declines to answer it.

So the design question is cardinality:

| Anchor | Out-of-band cost, N agents | Notes |
|---|---|---|
| Per-edge credential config | **N(N−1)** — 6 here, 12 at four | what `DEPLOYMENT_PLAN.md` does today |
| Peer URL + TLS | **N** — one string each | the card is origin-authenticated by Web PKI |
| One trusted JWKS / x.509 root | **1** | requires signed cards |

The cheapest anchor is one already deployed: **TLS.** A card fetched over HTTPS
from a unique hostname is not untrusted data — the Web PKI authenticates its
origin. The out-of-band fact needed is then just the peer's *URL*, which is a
string, not a credential. That is the quadratic-to-linear collapse, and it is
the practical answer to "how do you do that?"

### The split-card deployment, and what it costs

Which produces exactly the shape suggested: **two services per agent.**

```text
currency-gcp-card    --allow-unauthenticated        serves only the card
currency-gcp         --no-allow-unauthenticated     serves the agent
                     card advertises the private URL + its securitySchemes
```

Not a hack — it is the only way to honour the spec's bootstrap on a runtime
whose auth granularity is the whole service. But it is not free, and the costs
are the measurable part:

1. **Card drift becomes structural.** Two deployments, one truth. Finding 2
   already proves a card can disagree with reality inside a *single*
   deployment; splitting them guarantees the failure mode rather than merely
   permitting it. The card service must be redeployed in lockstep or it lies.
2. **It doubles the deployment surface** — three agents become six services.
3. **It does not port.** On Cloud Run the card service is just another
   container. On AgentCore and Foundry you cannot deploy half an agent that
   serves a static file, so the card moves to object storage (S3, Blob) or a
   separate ordinary web service — and the deployment story diverges per cloud,
   which is itself worth writing down.
4. **It breaks the TLS binding it relied on.** Once the card is served from
   somewhere other than the agent, TLS authenticates *the storage*, not the
   agent. The anchor from the table above evaporates precisely when you use it.

Point 4 is the one that closes the loop: **splitting the card out is what makes
signing necessary.** The two ideas are not alternatives, they are coupled. Move
the card off the agent to escape the auth gate, and `AgentCardSignature` is the
repair for the binding you just broke.

### Not a bootleg PKI — an unspecified one

`AgentCardSignature` is JWS (RFC 7515) over an RFC 8785 (JCS) canonicalization,
using the standard JWS key-discovery headers: `kid`, `jku`, `jwk`, `x5c`, `x5u`.
So A2A supplies the **certificate format** and then deliberately declines to
build the rest: no CA, no revocation, no expiry semantics, no required trust
anchor. Community guidance is explicit that a bare `jwk` carries little value
and that you should lean on an x.509 chain or a trusted JWKS URL — that is, on
the Web PKI you already have.

That is the right call for a protocol, and it means the honest statement is:
**A2A hands you a signed envelope and a note saying "bring your own anchor."**
Which is fine, provided a deployment writes down which anchor it chose. Almost
nobody does, and a mesh is where not having done so becomes visible — because
signing only starts to matter once cards are fetched from somewhere that is not
the agent, which is exactly what a mesh with a registry, a cache, or a split
card deployment creates.

Signing also does not fix correctness: it authenticates the card's *issuer*, not
its contents. A signed version of the current GCP card would be authentically
wrong, still advertising `http://0.0.0.0:8080`.

### Recommendation for this repo

Keep out-of-band env config for the six-edge probe — the probe is about the
edges, and changing discovery at the same time would confound it. Then treat
the split-card deployment as a **second, separately reported experiment** on one
agent: deploy it, measure what it costs, and report whether the card drifted.
That is a result. Reasoning about it is not.

**Other escape hatches, for completeness.** A gateway doing per-path auth in
front of the agent (reintroduces a component, probably a secret, and is the
privileged-single-point the topology already rejects); or fetching twice,
unauthenticated then authenticated, which does not help at all — the first fetch
is the one that 403s.

**To verify before publishing:** that AgentCore and Foundry gate the card the
same way Cloud Run does. One curl each, no token, against the deployed agents
from steps 2–3. If either serves its card unauthenticated, the claim narrows to
Cloud Run and must be scoped that way.

## The shared client library

No unified library exists (above). The smallest thing that fills the gap for
A2A specifically is a client each native agent imports, so that calling a peer
in another cloud is one call rather than a per-vendor reimplementation of every
finding in `docs/INTEROP.md`:

```python
from meshlib import MeshClient

peers = MeshClient.from_env()             # or from this agent's own card
reply = await peers.call("aws", prompt)   # auth, card repair, parsing, typing
```

**It is not new code — it is the existing findings, lifted.** Every behaviour
below already exists somewhere in this repo and is currently unavailable to the
agents because it lives in `clients/` and `coordinator/`, both of which only the
coordinator imports:

| The library must | Because | Lives today |
|---|---|---|
| Attach auth to the *client*, not the request | the card fetch is privileged | `coordinator/auth.py` |
| Repair the resolved card's interface URLs | finding 2 — `http://0.0.0.0:8080` | `clients/a2a_sdk.py` |
| Read artifacts, `status.message`, **and** agent-role history | finding 1 — each vendor puts the reply somewhere else | `clients/a2a_sdk.py::_task_texts` |
| Type failures by layer, walking `__cause__` | a 401 filed as `protocol` points at the wrong layer | `clients/base.py` |
| Log the raw provider response at every auth boundary | the raised message is not an observable | `coordinator/auth.py` |
| Report the auth mode actually used, per edge | a silent unauthenticated fallback must not read as federated | `MeshRun.auth_modes` |

That table is the argument for the library and probably the shape of the
article's closing section: **six ways a native-to-native mesh breaks, and the
one import that stops each of them.**

**Constraint: httpx plus the standard library, no vendor SDKs — including
`a2a-sdk`.** This is not purism. Finding 4 is that `google-adk` 2.4.0 and
`a2a-sdk` 1.x cannot coexist; a library that drags `a2a-sdk` into all three
runtimes reintroduces exactly that skew inside every agent, and the failure
would present as an import error in someone else's framework. The same
discipline `coordinator/auth.py` already applies for the same reason. The cost
is implementing A2A v1.0 JSON-RPC over raw HTTP rather than importing it —
tractable, and the only version of this library that is safe to import into a
runtime you do not control.

### The tension with the instrument

If every agent calls through the same library, the six-edge matrix stops
measuring three native client stacks and starts measuring **one client stack,
six times**. That is a strictly weaker instrument, and adopting the library
before the probe would erase the findings the probe exists to produce.

So the order is not negotiable: **probe native-first, then ship the library as
the remedy.** The library is the answer to the findings, not a substitute for
them — and an article that presents it without the six red cells that justify
it is a library nobody has a reason to adopt.

Keep the native clients reachable afterwards as a comparison mode, the same way
`a2a-sdk` stays as the neutral control. "The vendor's own client cannot express
this workaround, ours can" is only demonstrable if both still run.

## Order of work

1. Seams (above) — before any deployment, so AWS and Azure deploy into the shape
   the mesh needs rather than being retrofitted.
2. Deploy AWS, then Azure (`DEPLOYMENT_PLAN.md` steps 3.2 and 3.3). Unchanged;
   the mesh does not skip them, it raises what they must prove.
3. Six-edge probe with `direct` brains, **each agent using its own vendor's
   client** — fill the matrix, type every failure. This is the finding.
4. Extract `meshlib` from `clients/` + `coordinator/auth.py` and re-run the
   matrix through it. The delta between steps 3 and 4 is the library's evidence.
5. Only then, the cooperative route on top, so the edges are exercised in
   service of one answer rather than merely probed.

## Must not over-claim

- The predecessor did six edges. The claim is one mesh with every agent in both
  roles, not the edge count.
- Until step 3 runs, every cell above is a prediction. A green suite is not a
  result; this project's own history is the argument.
- If AgentCore or Foundry cannot mint outbound credentials, "keyless mesh" is a
  property of *some* edges, and the article must say which.
- `Resource: "*"` remains unfinished business on any AgentCore edge
  (`DEPLOYMENT_PLAN.md` open question 2). If it ships, disclose it.
