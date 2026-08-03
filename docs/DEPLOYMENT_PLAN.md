# Deployment plan

## Resume here — state at end of 2026-08-02

**Everything is deployed, enforcing, and idle at zero cost.** Nothing is
half-applied; there is no cleanup owed before starting tomorrow.

| Resource | State | Idle cost |
|---|---|---|
| `currency-gcp` (Cloud Run) | up, `--no-allow-unauthenticated` | none — `minScale` unset → 0 |
| `currency_aws` (AgentCore) | `READY`, SigV4 | sessions idle out at 900s |
| `currency-azure` (Container Apps) | up, Entra auth, `Return401` | none — **`minReplicas` set to 0 today** |
| `currency-coordinator`, `currency-matrix` (Cloud Run jobs) | ready | none — jobs bill only while executing |

Standing charges are the ACR **Basic** registry and the Log Analytics workspace
behind the Container Apps environment. Both small, neither compute.

**Two cold starts to expect, so neither is misread as a regression.** The GCP
agent measured 14024ms on a first call today against ~1000ms warm. Azure will
now do the same, because its `minReplicas: 1` — the setting that made it look
like the fastest cloud — was removed *after* every latency number in this repo
was recorded. **The hosted matrix and the mesh timings want re-running under
the equalised setting before anything is published from them.**

**Next: step 5, the AWS-rooted master.** It is the last thing before Article A.
The code is done and hermetically tested (`coordinator/aws_origin.py`), and
`AwsWorkloadCredentials` already resolves credentials on both ECS task roles
and Lambda env vars, so the host choice forces no code change. What does not
exist: any AWS-hosted master, a usable GCP workload identity pool (the existing
`svc.id.goog` one is not it), the AWS provider and its attribute condition, the
impersonation and invoker grants, and the deliberate Entra client secret.

**Cheapest first move, and it needs no deployment.** Create the pool and
provider with the attribute condition pinned to a *local* identity's ARN, and
exchange a signed `GetCallerIdentity` for a Google token from the laptop. That
exercises prediction 2's entire mechanism — including the documented trap where
the impersonation 403 names the service account while reading like a federation
failure — before any ECS or Lambda work exists. If it works the rest is
mechanical; if it does not, better to know now.

Two smaller debts, neither blocking: the Azure leg authorizes on audience alone
and wants an app role, and `currency-matrix` still needs the AWS and Azure
endpoints folded into its job definition rather than passed as execution
overrides.


## RESULT, 2026-08-02: three clouds, zero long-lived secrets

```
participants: gcp (google-id-token), aws (aws-sigv4), azure (entra-fic)

100 USD = 92 EUR @ 0.92 [3/3 clouds, agreed]
    gcp                  92 (1085ms)
    aws                  92 (1098ms)
    azure                92 (489ms)
100 USD = 15000 JPY @ 150 [3/3 clouds, agreed]

elapsed 1990ms
```

Issued by the coordinator running as a **Cloud Run job**, against three
deployed native agents on three clouds. Every credential the coordinator
attaches is short-lived and federated: a Google ID token to Cloud Run,
`AssumeRoleWithWebIdentity` → SigV4 to AgentCore, an Entra FIC exchange to
Container Apps. **No long-lived secret appears anywhere in the A2A call path**
— verified leg by leg, not inferred: the coordinator job's environment holds
endpoints, a role ARN, a tenant and a client ID, and no secret material at all.

That is the claim, and it is narrower than the one previously written here.
"No long-lived secret exists anywhere in the mesh" was false, and checking it
rather than restating it is what found the exception: **the Azure Container App
stores an ACR admin password** as secret
`currencymeshacrazurecrio-currencymeshacr`, with `adminUserEnabled: true` on
the registry, because `infra/deploy_azure.sh:80` pulls the image with
`--registry-password`. It is in the image-pull path rather than the call path,
and it is the only one of the three: GCP pulls from Artifact Registry and AWS
from ECR under their runtime identities, with no stored credential. So the
secretless property is real, and it stops one layer short of where the sentence
claimed — and on exactly the cloud whose inbound auth is also unenforced.
Fixable: Container Apps supports a managed identity for registry pull.

Three of the open questions are now answered — see the bottom of this file.
Three caveats, stated because they are easy to overlook:

- **All three legs now enforce, verified in both directions 2026-08-02.**
  Unauthenticated: **403** from Cloud Run on `/health` and the card, **403**
  unsigned from AgentCore, **401** from Container Apps. Authenticated: 3/3
  agreeing across three consecutive runs. Container Apps answered **200** on
  both probes until enforcement was configured the same day — that gap is
  written up as finding 10 in `docs/INTEROP.md`, and the fix cost no measurable
  latency. The Entra exchange on the Azure leg is real and would fail loudly if
  Entra refused it — but the endpoint it authenticates to does not check. That
  leg proves the credential can be *minted*, not that it is *required*, and
  `azure (entra-fic)` above is a statement about the client. See finding 10 in
  `docs/INTEROP.md`. **Closing this is the top of the queue**: it is the
  difference between a keyless mesh and a mesh that carries keys nobody checks.
- **`elapsed` exceeds max(legs) by ≈1s, and the per-leg numbers under-report.**
  Measured below. The fan-out is concurrent, but a one-time serial cost inside
  it delays the legs that start second and third — and their timers, which
  start when their coroutine first runs, never see the delay they suffered.
- Cold and warm differ by more than an order of magnitude on the GCP leg
  (14444ms vs ≈1100ms). Any single number here is one execution.

### Re-measured 2026-08-02, five deployed executions

The headline block above was re-run rather than trusted. It reproduces: run C
below landed on `elapsed 1990ms` against the recorded 1990ms, with per-leg
numbers within ~30ms of the recorded 1085/1098/489.

| Run | gcp | aws | azure | elapsed | max(legs) | gap |
|---|---|---|---|---|---|---|
| A (cold) | 14444 | 1179 | 513 | 14444 | 14444 | **0** |
| B | 1207 | 1413 | 486 | 2457 | 1413 | **1044** |
| C | 1069 | 1061 | 468 | 1990 | 1069 | **921** |
| solo gcp | 981 | — | — | 982 | 981 | **1** |
| solo aws | — | 2049 | — | 2049 | 2049 | **0** |
| solo azure | — | — | 1448 | 1448 | 1448 | **0** |

Plus two local unauthenticated runs, where `elapsed` equalled max(legs)
*exactly* — 340/340 and 213/213.

**So step 4's prediction is half right, and the half that fails is instructive.**
The legs are genuinely concurrent: solo, each leg's `elapsed` equals its own
latency, and locally the three-way `elapsed` equals the slowest leg to the
millisecond. The ≈1s gap appears only when several *authenticated* legs are
gathered at once, and run A shows why it is not a serial phase bolted on the
front — when one leg took 14.4s the gap vanished entirely, because the
warm-up overlapped the leg that dominated.

The mechanism the numbers point at: whichever coroutine is scheduled first pays
the one-time costs — module imports, DNS for the metadata server, the first TLS
handshake — and blocks the loop while doing the synchronous parts. The others
start late but then run *faster*, which is visible in the sharpest single
comparison here: **azure measures 468–486ms inside the mesh and 1448ms solo.**
It is not that Azure is faster under load; it is that in the mesh another leg
already paid the warm-up, and Azure's timer starts after it.

Two consequences worth carrying into the article. Per-leg latencies from a
three-way run **are not comparable with each other** — the first leg carries
warm-up the others skip. And `elapsed` is the only honest wall-clock number,
because it is the only one that contains the whole run.

Not yet isolated to a line. The next step is to instrument the fan-out, not to
reason further from arithmetic: two different assignments of the missing second
fit run B equally well.

Everything measured in `README.md`'s matrix is still local with `direct`
brains: the hosted matrix (step 4) has not been run.

Work in this order. Each step's output is what makes the next step meaningful.

> **Current scope, in order:** ~~deploy the AWS agent (3.2)~~ → ~~deploy the
> Azure agent (3.3)~~ → ~~close the Azure ingress~~ → ~~re-run mesh and matrix
> hosted with the GCP master (4)~~ → **move the master to AWS and compare (5)**
> → write Article A. Nothing else. Step 6 and `MESH_PLAN.md` are parked banks,
> not queues.
>
> Everything up to step 5 is now measured. **Step 5 is the point, and it is the
> only thing between here and the article.** Three agents stay fixed; the master
> is the variable. `coordinator/aws_origin.py` is written and hermetically
> tested; no token has been exchanged from an AWS root, and no AWS-hosted master
> exists.
>
> Two smaller debts, neither blocking: the Azure leg is audience-only and wants
> an app role, and `currency-matrix` still needs the AWS and Azure endpoints
> folded into its job definition rather than passed as execution overrides.

## 1. Decide hosting, because it decides the auth bill

The coordinator is the only component that mints credentials, so its host
determines how much identity work exists:

| Coordinator host | Outbound legs | Long-lived secrets |
|---|---|---|
| **Cloud Run** | GCP→AWS, GCP→Azure, GCP→GCP | potentially **zero** |
| AgentCore | AWS→Azure, AWS→GCP | ≥1; AWS→Azure likely unavoidable |
| Foundry | Azure→AWS, Azure→GCP | 1–2, both unproven |

**Decision: Cloud Run.** It is the only runtime proven to mint workload OIDC
tokens with an arbitrary audience, which is what made GCP→AWS keyless in
`adk-bedrock-a2a-currency`.

## 2. Put the auth seam in before the first deployed peer — **done, unexercised**

`coordinator/auth.py`: `credentials_for(peer, endpoint) -> httpx.Auth | None`,
re-exported from `coordinator/participants.py` because that is the interface it
hangs off.

`httpx.Auth` is the shape, because it is the only one that spans both a bearer
header and a signature over the request body — and all three vendor client SDKs
accept an `httpx.AsyncClient`, so one seam covers all three matrix rows. The
credential is attached to the *client*, not the request, which means **the
agent-card fetch carries it too**. Discovery is privileged on all three clouds
and a card fetch that 403s while the call would have succeeded surfaces as a
protocol error, nowhere near auth.

No vendor SDK is imported: httpx plus the standard library, including the SigV4
signer. The coordinator reaches three clouds; making it carry three clouds' auth
libraries to do so would be the wrong trade.

Configuration is per-peer and environmental, so the same image runs the local
mesh (every peer `none`) and the deployed mesh without a code change — which is
what keeps the local matrix a protocol instrument rather than an identity test:

```
GCP_A2A_AUTH=google-id-token   [GCP_A2A_AUDIENCE=<defaults to service root>]
AWS_A2A_AUTH=aws-sigv4         AWS_A2A_ROLE_ARN=…  AWS_A2A_REGION=…
                               [AWS_A2A_AUDIENCE=sts.amazonaws.com]
                               [AWS_A2A_SIGNING_SERVICE=bedrock-agentcore]
AZURE_A2A_AUTH=entra-fic       AZURE_A2A_TENANT_ID=…  AZURE_A2A_CLIENT_ID=…
                               [AZURE_A2A_SCOPE=<client-id>/.default]
```

The mode actually used is recorded per leg in `MeshRun.auth_modes` and per cell
in the matrix report, rather than inferred from config afterwards — "which legs
were keyless" is a claim the artifact has to be able to back on its own, and a
leg that silently fell back to an unauthenticated call must not be mistakable
for a federated one.

**Raw provider response logged at every boundary**, whole and unparsed, on
failure. Both discriminators are carried through to the caller: STS
`InvalidIdentityToken` arrives with the "no IAM OIDC provider for
accounts.google.com / check `format=full`" hint, `AccessDenied` with the
`:oaud` vs `:aud` one, and Entra failures surface their AADSTS code.

**Status: 24 hermetic tests, no cloud.** They assert the mint sends
`format=full`, that the signature covers the body, that the signing key matches
AWS's published vector, and that each denial names the right layer. What they
cannot assert is that any real provider accepts any of it — **not one token has
been minted against a real endpoint.** Code-complete with a green suite is not
a result; that is what step 3 is for.

## 3. Deploy one leg at a time, cheapest-proof-first

1. **GCP→GCP** — ID token, `roles/run.invoker`. Proves the seam works with the
   least moving parts. **Done, 2026-07-31.** `./infra/deploy_gcp.sh` — see
   "What the first leg actually proved" below.
2. **GCP→AWS** — metadata mint → STS `AssumeRoleWithWebIdentity` → SigV4.
   Mechanism already proven elsewhere; port it rather than reinvent.
   **Infrastructure written 2026-08-02, not yet run**: `./infra/deploy_aws.sh`,
   `infra/Dockerfile.aws`, `infra/aws-trust-policy.json`.

   **DEPLOYED 2026-08-02.** `currency_aws` on AgentCore Runtime,
   `serverProtocol=A2A`, SigV4 inbound, status `READY`. IAM: exec role plus
   `currency-aws-federated`, whose trust policy pins
   `accounts.google.com:sub` to `101913873674028276612` — the numeric unique ID
   of `currency-coordinator@aisprint-491218`. Negative controls: **403 unsigned**
   on both the invocations path and the agent card. A signed call returns **200**.

   Three defects found within minutes, written up as findings 6–8 in
   `docs/INTEROP.md`: AgentCore strips the `A2A-Version` header (the predicted
   third version-skew mechanism, reproducing), AWS's documented A2A example is
   a protocol version behind, and **our own SigV4 signer was not double-encoding
   the canonical path** — invisible everywhere except a URL with an embedded
   ARN. The thesis reproducing on schedule, again.

   Still unproven: **no GCP→AWS token has been exchanged.** The calls above were
   signed with local credentials, which tests the agent, the runtime and the
   signer but *not* the federation. That needs the master running on Cloud Run.

   *Host: **AgentCore Runtime**.* Generic compute was considered and rejected:
   an agent runtime is where an AWS agent goes, and hosting this one on Lambda
   would make the mesh two agent runtimes and a function — conceding the premise
   the article rests on, and breaking comparability with the predecessor's
   18.8–25.1 s hosted-runtime measurements.

   **AgentCore's A2A contract forced three code changes**, none of which were
   guessable from the local mesh:

   - **`GET /ping` returning `{"status": "Healthy"}`** — added to
     `agents/serving.py`. The pre-existing `/health` is not what AgentCore
     polls, and a container that fails the ping never reaches the point of being
     invoked. `time_of_last_update` is deliberately omitted: a timestamp that
     advances every ping reads as a continuous status change, stops the idle
     timeout from firing, and leaks sessions until `MaxLifetime`.
   - **Port 9000 at the root path, ARM64** — not 8080/`/invocations`, which is
     the *HTTP* protocol's contract. An accidentally-amd64 image is accepted by
     ECR and fails at invoke time with an exec-format error naming neither the
     architecture nor the image.
   - **`X-Amzn-Bedrock-AgentCore-Runtime-Session-Id` on every request**,
     including the card fetch. The auth seam had no way to set a header, so
     `AwsSigV4Auth` gained `extra_headers` — set *before* signing and named to
     the signer, so the session header falls inside the signature rather than
     beside it. One session per process, not per request: AgentCore keeps a
     session alive per ID, so minting one per quote would burn the quota.

   The signing service stays `bedrock-agentcore`, which was already the default.

   **`deploy_aws.sh` grants `InvokeAgentRuntime` scoped to `<arn>` and
   `<arn>/*` on purpose** — that is open question 2, and starting at
   `Resource: "*"` would mean never learning whether it was needed. If the card
   fetch 403s while the invoke succeeds, the predecessor finding reproduces;
   `./infra/deploy_aws.sh scope-test` prints the widening command and what each
   outcome means. Enable data-plane CloudTrail events first, or the denial is
   near-invisible.

   `PUBLIC_URL` is set in a second pass, because the card must advertise an
   invocations URL derived from an ARN that does not exist until the runtime
   does. Without it the card advertises the bind address — finding 2, which
   survived into production precisely because locally those addresses coincide.
3. **GCP→Azure** — Entra Federated Identity Credential trusting
   `accounts.google.com`, subject = the SA's unique ID. This was the unproven
   one and the one worth writing up.

   **DEPLOYED 2026-08-02, half-proven.** `currency-azure` on Container Apps
   (`westus2`, resource group `currency-mesh-rg`), the Agent Framework
   `A2AExecutor` agent unmodified, external ingress on 8080, `PUBLIC_URL` set in
   a second pass exactly as on the other two clouds — the card must advertise an
   ingress FQDN that does not exist until the app does, which is finding 2 for
   the third time.

   **The identity half worked first try, and it was the leg feared most.** The
   FIC is `issuer=https://accounts.google.com`,
   `subject=101913873674028276612` (the coordinator SA's *numeric* unique ID),
   `audience=api://AzureADTokenExchange`. The AWS `:aud`-means-`azp` trap does
   not mirror onto Entra. The one rule that does invert is the one
   `infra/deploy_azure.sh` was written around: **AWS federates with Google
   natively and an explicit OIDC provider breaks it; Entra requires the FIC to
   be created explicitly.** Opposite rules, identical-looking task.

   **What is not proven: inbound enforcement.** Container Apps external ingress
   is public, and nothing sits in front of the app, so an unauthenticated
   `curl` gets **200** on both `/health` and the agent card while the other two
   clouds get 403. The coordinator does mint and exchange a real Entra token —
   `coordinator/auth.py:255` raises if `login.microsoftonline.com` refuses — so
   the exchange is a genuine result and open question 3 is genuinely answered.
   But nothing on the receiving end requires it.

   **And it carries the mesh's one long-lived secret**, in the image-pull path:
   an ACR admin password stored as a container-app secret, because the deploy
   script uses `--registry-password` against an admin-enabled registry. Neither
   other cloud has an equivalent. Two independent things to fix on the same
   leg, and both are Azure-specific defaults rather than anything A2A asked for.

   Until that is closed, the honest per-leg statement is: GCP and AWS are
   authenticated end to end with measured negative controls; **Azure is
   deployed, federated on the client side, and unenforced on the server side.**
   Finding 10 in `docs/INTEROP.md` records why that distinction cannot be
   inferred from the mode string, and `./infra/deploy_azure.sh verify` prints
   the warning at the point of use.

## What the first leg actually proved (2026-07-31)

Deployed in `aisprint-491218` / `us-central1`:

| Resource | What it is |
|---|---|
| service `currency-gcp` | the ADK agent, `--no-allow-unauthenticated` |
| job `currency-coordinator` | the CLI, SA `currency-coordinator@`, `GCP_A2A_AUTH=google-id-token` |
| job `currency-matrix` | the matrix, one server column |

The coordinator runs **as a Cloud Run job**, not locally, and that is not a
convenience. A user credential cannot mint an arbitrary-audience ID token at
all — `gcloud auth print-identity-token --audiences=<url>` fails outright with
*"Invalid account type for `--audiences`. Requires valid service account."* The
laptop cannot exercise this path. That is the sharpest available statement of
why the coordinator's host is the decision that sets the whole auth bill.

**Positive:** `100 USD = 92 EUR`, one cloud, `643ms`. Auth mode reported as
`google-id-token` in the run envelope.

**Negative controls** — an authenticated leg is unproven without them:

| probe | result |
|---|---|
| no token | **403** on both `/health` and the agent card |
| workload token, deliberately wrong audience | **401** on the card fetch, exit 1 |
| user token, audience = gcloud's own OAuth client ID | **200** |

**The first row turned out to carry a second finding.** `403` on *both*
`/health` and the agent card is not two denials, it is one: Cloud Run's IAM
check runs before any application routing exists, so its granularity is the
whole service. That means A2A's designed bootstrap — fetch the public card, read
its `securitySchemes`, then authenticate — is not expressible here, because the
card fetch is what gets denied. See "the bootstrap paradox" in
[`docs/MESH_PLAN.md`](MESH_PLAN.md); step 6 below is the experiment that follows
from it.

That last row is worth keeping. Cloud Run accepted an ID token whose audience
was `32555940559.apps.googleusercontent.com` — not this service's URL — because
for an interactive user principal it is IAM that authorizes, and the audience
check is not what closes the door. It is the same lesson as the AWS `:oaud`
trap from the other side: **audience is caller-chosen, so audience alone is
never authorization.** The binding is what authorizes.

**Latency.** 643–731ms coordinator→agent, both in `us-central1`, against 66ms
for the identical code locally. The predecessor series predicted 1.7–2.1s to a
Cloud Run container; this is well inside that. Note this is an **in-cloud hop**
— both ends are GCP — so it belongs in the matrix labelled as such and must not
pad the interop claim.

**Two defects, neither catchable locally**, both found within minutes of the
first authenticated call by code with a green 69-test suite: a 401 misfiled as
a protocol failure, and a totally failed run exiting 0. Written up under "Found
by deploying" in `docs/INTEROP.md`, along with the confirmation that finding 2
reproduces — and that the client it breaks is ADK's own.

This is the project's thesis reproducing on schedule. Code-complete plus a
green suite was, again, not a result.

## 4. Re-run the matrix hosted, and expect it to move — **DONE 2026-08-02**

Two executions of the full 3×3 against all three deployed agents, issued from
the `currency-matrix` Cloud Run job with every server authenticated. **8/9**,
the same cell failing both times:

```
client \ server  gcp               aws               azure
a2a-sdk          ok 1056ms         ok 1050ms         ok 443ms
agent-framework  ok 412ms          ok 885ms          ok 377ms
google-adk       transport         ok 833ms          ok 407ms

auth: aws=aws-sigv4, azure=entra-fic, gcp=google-id-token
failures:
  google-adk -> gcp: cannot reach https://currency-gcp-...run.app: All connection attempts failed
```

Three things worth carrying forward:

- **The failing cell is ADK against ADK**, hosted — finding 2 in a full grid.
  The job exits 1, which is the fix from "found by deploying" working: a run
  with a dead cell no longer reports green.
- **Cold start dominates a single reading.** The first execution put
  `a2a-sdk`→GCP at 6912ms against 1056ms warm.
- **The prediction of 18.8–25.1s to a hosted agent runtime did not reproduce,
  and should not have.** AgentCore lands at 0.8–1.1s because these cells are
  `direct`-brain. The predecessor's own explanation was that the leg tracks the
  remote's *model and runtime*; zero out the model and ~95% of it goes away.
  That is the finding confirmed, not overturned — and it is the argument for
  keeping `direct` as the matrix brain.

No job definition was mutated to get this: `gcloud run jobs execute` takes
`--args` and `--update-env-vars` overrides, so the hosted grid ran without the
`currency-matrix` job permanently gaining the AWS and Azure endpoints. Folding
them in permanently is the remaining chore.

### Original plan

Current cells are 7–864 ms because everything is local and `direct`-brain. The
predecessor series measured 1.7–2.1 s to a Cloud Run container and 18.8–25.1 s
to either hosted agent runtime. **That is not a regression** and the article
must not read like one — the A2A leg tracks the remote's model and runtime, not
the protocol.

Consensus latency should land at ≈ max(legs), not the sum, provided the
coordinator issues all three concurrently. Verify that rather than assume it.

## 5. Move the master — this is the experiment

Steps 1–4 produce a demo: three native agents, one question, one answer. This
step turns it into an experiment, by making the master's host the only variable.

**Same three agents, same question, same answer. Different master. Different
auth bill.** That is the article.

### What it tests

The table in step 1 is a *prediction* and nothing has ever checked it:

| Master host | Outbound legs | Predicted secrets |
|---|---|---|
| Cloud Run | GCP→AWS, GCP→Azure, GCP→GCP | zero |
| AWS | AWS→GCP, AWS→Azure | ≥1, AWS→Azure "likely unavoidable" |

### Registered predictions

1. **GCP master: 3/3 keyless. — HELD 2026-08-02, with one leg's evidence
   weaker than the other two.** The coordinator reached all three clouds
   carrying no long-lived secret, and all three credential exchanges are real:
   a metadata-minted ID token, an `AssumeRoleWithWebIdentity` → SigV4 chain, and
   an Entra FIC exchange that raises if Entra refuses. What differs is the
   proof. GCP and AWS each denied an unauthenticated caller (**403**), so on
   those legs the credential is demonstrably *load-bearing*. Container Apps
   answered **200**, so on the Azure leg "keyless" is true of the master and
   untested at the peer — the prediction is about the master's secret bill and
   that part holds, but do not let it read as three enforced legs.
2. **AWS→GCP: keyless.** GCP Workload Identity Federation accepts a SigV4-signed
   `GetCallerIdentity` request as the credential, so the master needs no JWT —
   which matters, because it means this leg does *not* depend on whether AWS can
   mint OIDC.
3. **AWS→Azure: needs a secret.** Entra wants a JWT assertion and AWS does not
   mint one outside EKS/IRSA or Cognito. If this holds, it is the measured
   boundary of the secretless property and the most valuable single result here.
4. **The answer is identical from both masters.** If it is not, that is a much
   bigger finding than any of the above.

### Scoping

**The master is a CLI job, not an agent.** Put the AWS master on ECS or Lambda,
mirroring the Cloud Run job. Do *not* force it into AgentCore: "can AgentCore
mint a workload OIDC token" is a question about hosting *agents*, it is open
question 1, and answering it here would conflate two variables. It stays banked
with `MESH_PLAN.md`.

Report the auth mode per leg for both runs, as `MeshRun.auth_modes` already
does. A leg that silently fell back to unauthenticated must not read as
federated — that is the whole evidentiary basis of the comparison.

### Progress 2026-08-03 — GCP trust built, one code gap closed, one blocker found

**Built in GCP**, and this half is done:

| Resource | Value |
|---|---|
| pool | `currency-mesh-aws` (project `aisprint-491218`) |
| provider | `currency-mesh-master`, AWS account `106059658660` |
| attribute mapping | `google.subject=assertion.arn`, `attribute.aws_role=assertion.arn.extract('assumed-role/{role}/')` |
| attribute condition | `attribute.aws_role=='currency-mesh-master'` — the **role** is pinned, not merely the account |
| impersonation | `roles/iam.serviceAccountTokenCreator` on `currency-coordinator@` for that principalSet |

**Built in AWS:** role `currency-mesh-master`, trusted by `ecs-tasks.amazonaws.com`
for the deployed master and by the account root for local proving.

**Finding 11 — the seam had no AWS → AWS mode.** Discovered by trying to run
this step. `aws-sigv4-workload` and `AwsWorkloadSigV4Auth` now close it, with
five tests. See `docs/INTEROP.md`; the short version is that the GCP-rooted
signer hard-codes an `AssumeRoleWithWebIdentity` preamble that an AWS-rooted
master cannot perform and does not need. Suite is 111 collected, 100 passed,
11 skipped.

**Blocked: nothing has been exchanged against Google yet.** The plan's cheap
de-risk — prove the exchange from a laptop before building AWS hosting — does
not work here, for a reason worth recording rather than working around:

- **The local AWS credential is the account root**, and *"roles may not be
  assumed by root accounts"*. So the laptop cannot present the assumed-role ARN
  the provider condition pins.
- A root-pinned provider (`laptop-proving`, still present) was created to prove
  the mechanism instead, and it is a legitimate test of everything except the
  role condition. It could not be run either: the only way to hand root's static
  keys to the resolver is to export them into the environment, and that is both
  the anti-pattern this project exists to avoid and blocked here by policy.

So the remaining work is genuinely gated on **AWS compute with a role
attached**, which was always required — the de-risk was optional and is now
known not to be available. Next: ECS Fargate `run-task`, reusing the existing
ARM64 image, which already contains `coordinator` and `clients`, with a command
override. Task role `currency-mesh-master`; it still needs
`bedrock-agentcore:InvokeAgentRuntime` and `GetAgentCard` for the AWS → AWS leg.

**Clean-up owed:** delete the `laptop-proving` provider and its
`principal://...subject/...root` binding once the ECS path works. A root-pinned
federation provider is not something to leave in place.

### Built, 2026-08-02 — code only, nothing exchanged

`coordinator/aws_origin.py`, plus two modes in the registry and 20 tests
(`tests/test_aws_origin.py`). Suite is 91 collected, 80 passed, 11 skipped.

**Status: not one token has been exchanged against a real endpoint.** The tests
assert the *shape* of what is sent — that the target-resource header is inside
the signature, that the subject token is a `GetCallerIdentity` we never send,
that a denial names the right layer. None of them can assert that Google
accepts any of it. Code-complete with a green suite is not a result.

What building it surfaced:

1. **AWS → GCP needs no JWT, which decouples it from the open question.** Google
   accepts an AWS-shaped subject token: a SigV4-signed `GetCallerIdentity`
   request, serialised and handed over unsent, which Google replays to learn who
   signed it. So this leg does *not* depend on whether an AWS runtime can mint
   OIDC. Prediction 2 is now not merely likely but structurally sound.

2. **It is two round trips, not one.** The STS exchange yields an *access*
   token; Cloud Run validates an **ID** token whose audience is its own URL. So
   the leg is exchange → impersonate → call, against one metadata hop for the
   GCP-rooted equivalent. The impersonation needs
   `roles/iam.serviceAccountTokenCreator`, and its 403 names the *service
   account* — so the most misleading denial in this leg points at impersonation
   while sounding like a federation failure. `_impersonation_detail` says so
   explicitly.

3. **The signer had to change.** `_sign_request` hard-coded which headers it
   signed. Google rejects a subject token whose `x-goog-cloud-target-resource`
   was present but *unsigned*, with a message naming neither the header nor the
   signature. Now takes `extra_signed_headers`; a test asserts the header lands
   inside `SignedHeaders=`.

4. **`entra-client-secret` is implemented as a deliberate non-solution.** It
   warns on construction, reports a distinct mode, and `is_keyless()` returns
   False for it and True for everything else. A run that quietly used a secret
   must not be summarisable as though it had not — so the distinction is
   reported per leg, not inferred from topology afterwards.

5. **The seam wants to be one module and the two roots pull it apart.**
   `aws_origin` imports the signer and cache types from `auth`, and `auth`'s
   registry dispatches into `aws_origin` — resolved with a function-level import.
   Tolerable at two roots. At three it wants a `credentials/` package.

6. **A test guard that did not guard** — see "found by building" in
   `docs/INTEROP.md`. Not an auth issue, but found here.

### Why this answers "it needs a master"

A2A is client/server. There is no peer discovery, no gossip, no election, so
something must initiate and every A2A mesh is a star or a chain rooted
somewhere. That is a property of the protocol, not a defect in this design, and
the honest claim is **"no privileged source," not "no privileged component"** —
median consensus means the master cannot move the answer, only fail to collect
it.

Moving the master demonstrates that rather than asserting it: the root changes,
the answer does not.

## 6. The split-card experiment

**Parked — though technically unblocked.** Every other remaining step waits on
the AWS or Azure deploy; this one needs only the GCP agent, which is already up,
so it *could* run today. It should not. The current scope is steps 3.2–3.3 and
the three-cloud writeup. This is recorded here because it is the cheapest
unexercised claim in the project and the obvious next one afterwards.

**What it tests.** Whether the spec's bootstrap can be honoured on a runtime
whose auth granularity is the whole service, by splitting the card off the
agent:

```text
currency-gcp-card    --allow-unauthenticated       serves only the agent card
currency-gcp         --no-allow-unauthenticated    serves the agent
                     card advertises the private URL + its securitySchemes
```

A client with no credentials fetches the card, reads the schemes, obtains a
token, and calls the agent. That is the flow the spec describes and that the
current deployment cannot perform.

**Predictions, registered before running.** The experiment is worth doing
whichever way each lands:

1. The **card drifts**. Two deployments and one truth; finding 2 already proves
   a card can disagree with reality inside a *single* deployment. Expect the
   split card to go stale against the agent at least once during ordinary
   redeploys — and specifically expect it to keep advertising
   `http://0.0.0.0:8080` unless the card service is authored by hand rather than
   generated by `to_a2a()`.
2. The **TLS binding breaks**. Once the card is served by a different service,
   TLS authenticates the card host, not the agent. The anchor the whole scheme
   relied on evaporates at the moment of use, which is what makes
   `AgentCardSignature` necessary rather than optional.
3. It **does not port**. On Cloud Run the card service is another container. On
   AgentCore and Foundry there is no way to deploy half an agent serving a
   static file, so the card must move to object storage or a separate web
   service — diverging the deployment story per cloud. Verify rather than assume.

**What to measure and report:**

| | |
|---|---|
| Does the unauthenticated card fetch actually succeed | yes/no, with the response |
| Does a credential-less client complete the full flow | card → scheme → token → call |
| Card/agent drift | did they diverge, after how many redeploys, detected how |
| Deployment cost | services per agent, and what a third cloud would need |
| Latency delta | extra round trip vs. the out-of-band path |

**What would make it a negative result:** the card service is trivially
deployable, never drifts, and the flow works. That is worth publishing too — it
would mean the split-card pattern is simply the correct way to deploy an A2A
agent on a managed runtime, and that the current out-of-band config is the
shortcut rather than the only option.

**Relationship to the mesh.** Keep this *separate* from the six-edge probe in
`docs/MESH_PLAN.md`. That probe measures edges; changing discovery at the same
time would confound it. Run split-card on one agent, report it on its own, and
only fold it into the mesh if it wins.

## Keep the two axes separate

There are two orthogonal axes — local↔hosted and `direct`↔`llm` — so four
combinations, and only one is the headline.

**Keep `direct` as the matrix brain even after deploying.** The 3×3 grid is a
protocol instrument; its value is that a red cell is unambiguously a protocol
failure. Run `llm` only for the consensus demo, where model divergence is the
point. Otherwise a throttled Bedrock call turns an interop cell red and costs
an evening debugging A2A that is not broken.

## Open questions

1. **Can AgentCore Runtime mint a workload OIDC token?** If yes, a fully
   secretless mesh is reachable from any host and the result generalizes. If
   no, "zero secrets" is a property of the Cloud-Run-hosted topology
   specifically, and the article must scope the claim that way. Unresolved.
2. **ANSWERED 2026-08-02 — and the predecessor misdiagnosed it.** The card
   fetch is a *separate IAM action*, `bedrock-agentcore:GetAgentCard`, not
   `InvokeAgentRuntime`. Granting only the invoke yields an agent you may call
   but may not discover, and since every A2A client resolves the card first,
   the call never happens. **Resource scoping was never the problem**: widening
   to `Resource: "*"` still failed, and `runtime/<id>` + `runtime/<id>/*` works
   once the action is present. Nothing needs to ship with `Resource: "*"`.

   Two lessons. The denial arrives as a bare 403 on a URL under
   `/invocations/`, so it reads as the invoke being refused. And it cost a
   rebuild to see, because the 403 *body* was being discarded — the body names
   the action outright. Log the provider's own words at every boundary,
   including the ones that are not the identity provider.
3. **ANSWERED 2026-08-02: `sub`, and it is the SA's numeric unique ID.** The
   FIC is `issuer=https://accounts.google.com`, `subject=101913873674028276612`,
   `audience=api://AzureADTokenExchange`, and it worked first try. The AWS
   `:aud`-means-`azp` trap does **not** mirror onto Entra — this was the leg
   feared most and it was the least trouble of the three.
4. **ANSWERED 2026-08-02: all three platforms differ, and the bootstrap finding
   narrows.** The `curl`s were run. Cloud Run: 403 on both `/health` and the
   card. AgentCore: 403 unsigned, and the card is behind a *different IAM
   action* than the agent (finding 8). Container Apps: **200 on both** — it
   serves its card unauthenticated.

   The stated consequence therefore fires: "managed runtimes enforce at the
   service rather than the path" was an inference from one platform and does not
   generalise. The scoped claim is that A2A assumes a public card and each
   platform's auth granularity independently decides whether that holds —
   impossible on Cloud Run, a separate grant on AgentCore, free on Container
   Apps. Finding 10 in `docs/INTEROP.md`. Caveat on the scope of the answer:
   this measures **Container Apps, not Foundry**, so the Foundry half of the
   original question is still open should the Azure agent ever move there.
5. **Which trust anchor does this mesh actually use?** A2A supplies the
   signature format and no anchor — no CA, no revocation, no expiry. Today the
   answer is out-of-band env config; after step 5 it may be TLS on the card
   host, and with signing it would be a JWKS URL or x.509 root. Whichever it
   ends up being, the deployment has to state it. Almost none do, which is most
   of why this is worth writing up.
