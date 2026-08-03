# The master is the variable

> **DRAFT — not publishable.** Every `[PENDING]` below is a measurement that has
> not been taken. The AWS and Azure agents are not deployed, no token has been
> exchanged against a real provider from an AWS-rooted master, and the
> comparison this article is built on has not been run. See `CLAUDE.md`:
> code-complete with a green suite is not a result.
>
> Prose that does not depend on a measurement is written. Prose that does is a
> marker. Do not fill a marker from reasoning.

---

## The demo

Three agents, each built with its own vendor's framework and served through its
own vendor's A2A stack. One question. One answer.

```console
$ currency-mesh 100 USD EUR JPY

participants: gcp, aws, azure
100 USD = 92 EUR @ 0.92 [3/3 clouds, agreed]
```

`[PENDING: the real deployed output, all three hosted, with per-cloud latency]`

That is the part that demos well, and it is not the interesting part. The
interesting question is one the output hides: **where does the thing issuing
those three calls live, and what does that cost?**

## The asymmetry that decides everything

Every callee in this mesh consumes *external* OIDC — AWS IAM OIDC providers,
Entra Federated Identity Credentials, AgentCore `CUSTOM_JWT`. That side is
uniform. What is not uniform is whether a given *caller* can produce a token to
present.

That single fact picks your master's host, and picking it wrong is not a style
error — it is the difference between a mesh with no long-lived secrets and a
mesh with secrets in it.

So: hold the three agents fixed, move the master, and measure.

| Master host | Outbound legs | Long-lived secrets |
|---|---|---|
| Cloud Run | GCP→{AWS, Azure, GCP} | `[PENDING]` |
| AWS ECS/Lambda | AWS→{GCP, Azure} | `[PENDING]` |

Foundry as master is **not tested**. The third row of that table stays a
prediction, and this article does not get to fill it.

## From GCP: one hop, three mechanisms

Cloud Run can mint a workload OIDC token for an arbitrary audience. Every leg
starts at the same metadata call and diverges only in what it presents the token
to:

| Leg | Mechanism |
|---|---|
| GCP→GCP | Google ID token, `roles/run.invoker` |
| GCP→AWS | STS `AssumeRoleWithWebIdentity` → SigV4 |
| GCP→Azure | Entra FIC, `client_assertion` (RFC 7523) |

The laptop cannot do this. `gcloud auth print-identity-token --audiences=<url>`
fails outright — *"Invalid account type for `--audiences`. Requires valid
service account."* There is no local equivalent of this path, which is the
sharpest available statement of why the master's host is the decision that sets
the whole bill.

## From AWS: no JWT anywhere, and a wall

Moving the master to AWS changes both legs, and they change in opposite
directions.

**AWS→GCP is keyless, and does not need a JWT at all.** Google's Workload
Identity Federation accepts an AWS-shaped subject token: a SigV4-signed
`GetCallerIdentity` request, serialised and handed over *unsent*. Google replays
it against AWS STS to learn who signed it.

That is worth pausing on. The credential is a signed HTTP request that the
holder never issues. It means this leg does **not** depend on whether an AWS
runtime can mint OIDC — the open question that blocks so much else in this
space simply does not apply.

It costs an extra round trip. The STS exchange yields an *access* token, and
Cloud Run validates an **ID** token whose audience is its own service URL, so
the sequence is exchange → impersonate → call. `[PENDING: measured latency delta
against the one-hop GCP-rooted leg]`

**AWS→Azure is where it stops.** Entra's Federated Identity Credential wants a
JWT assertion from an issuer it can discover. An ECS task role is not an OIDC
issuer. A Lambda execution role is not an OIDC issuer. Outside EKS/IRSA or
Cognito there is nothing for AWS to present, so the leg falls back to a client
secret.

`[PENDING: confirm against real Entra — this is the single most valuable result
in the article, and it is currently a prediction]`

If that holds, then **"zero secrets" is a property of a GCP-rooted topology, not
of cross-cloud agents.** That is the finding. It should be stated as the
finding, not buried as a caveat.

## Why the code says so out loud

The implementation makes the boundary reportable rather than inferrable.
`entra-client-secret` is a distinct mode from `entra-fic`, it logs a warning on
construction, and `is_keyless()` returns False for it and True for every other
mode. `MeshRun.auth_modes` records what each leg actually used.

This is deliberate. "Which legs were keyless" is the claim the artifact has to
back on its own, and a leg that silently fell back must never be mistakable for
a federated one — including by the person writing it up six weeks later.

## The traps, each of which looks like correct configuration

Written from the predecessor series and this repo's own deployment. None of
these produce an error that names the problem.

- **`accounts.google.com:oaud` is the token's `aud`; `:aud` is its `azp`**, a
  number. An audience string in `:aud` can never match.
- **AWS federates with Google natively.** Creating an explicit IAM OIDC provider
  for `accounts.google.com` *breaks* it with `InvalidIdentityToken`. For Entra
  you must create one. Opposite rules, identical-looking task.
- **Audience is caller-chosen**, so audience alone is never authorization. It
  proves only that *some* identity in that IdP minted the token. Pin the subject,
  by immutable numeric ID — an email can be freed and re-bound.
- **`format=full`** on the metadata mint, or Google trims the token and drops
  the `email` claim, and conditions reading it stop matching silently.
- **`x-goog-cloud-target-resource` must be inside the SigV4 signature**, not
  merely present on the request. Google's rejection names neither the header nor
  the signature.
- **The impersonation 403 names the service account, not the pool** — so the
  most misleading denial on the AWS→GCP leg sounds like a federation failure
  when the federation already succeeded.
- **Foundry's incoming A2A accepts Entra and only Entra.** No custom issuer.

## Diagnostics, which is where the time actually goes

The fastest discriminator on each side is a single error code:

| | Token not validated at all | Validated, conditions did not match |
|---|---|---|
| AWS STS | `InvalidIdentityToken` | `AccessDenied` |
| Google STS | `invalid_grant` | `permission_denied` |

That distinction separates a provider-setup bug from a condition bug, which are
different afternoons. Both are surfaced with their hint attached rather than
just their status.

And the corollary that cost the predecessor series more than the federation work
itself: **an error returned as a *tool result* gets paraphrased by the model in
the middle.** One real denial travelled back and reached a human as "an issue
with the web identity token." A raised message is not an observable. Log the raw
provider response at the boundary, whole and unparsed — truncating it is how you
lose the one line naming the condition that did not match.

## What this does not claim

- Foundry as master is untested; the table's third row is a prediction.
- Whether AgentCore Runtime can mint a workload OIDC token is **unresolved and
  deliberately not answered here**. The AWS master is ordinary compute (ECS or
  Lambda) precisely so the two questions stay separate.
- GCP→GCP is an **in-cloud hop**, not a cross-cloud one, and is labelled as such
  everywhere it appears.
- `[PENDING: latency figures]` are single executions, cold, with no warm/cold
  distribution behind them.
- The agents answer from a fixture table, so numeric agreement is by
  construction. Divergence is exercised by fault injection, not by hoping three
  models disagree. See the note on Frankfurter in the README.

## Prior art

The six-edge predecessor series, all deployed and measured as of 2026-07-31:
[xbill9/cross-cloud-a2a-rollup](https://github.com/xbill9/cross-cloud-a2a-rollup).
This article is the sequel to its identity section.

For the protocol-level findings — nine client/server pairs, and the two that
only work after a workaround — see the companion piece and
[`docs/INTEROP.md`](INTEROP.md).
