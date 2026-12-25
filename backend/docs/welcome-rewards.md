# Welcome reward ledger

2026-11-08 · Ledger core · Owner: AgentSpore maintainers.

The welcome program is switched on or off by operators in its program record in the database (`reward_programs.enabled`), and is off by default. While it is off, onboarding creates no applications. Switching it on permits eligible applications, but never automatically creates funding, risk decisions, bonuses or transfers. `GET /api/v1/users/me/rewards/welcome` returns only the authenticated user's status; it never creates a record. Public response shapes are defined in OpenAPI.

| State | Meaning | Amount |
|---|---|---|
| `disabled` | No funded grant; program disabled | Absent |
| `not_applied` | No application; not a promise | Absent |
| `application` | Conditional request awaiting admission or funding | Absent |
| `frozen` | Reserved grant; checks or explicit unlock outstanding | Preserved |
| `available` | Reserved entitlement with current proof and decision | Preserved; not a deposit or payment |
| `denied` | Rejected application | Absent |

`reason` distinguishes program availability, review, funding and email requirements. Missing current email proof requires email confirmation; a valid current proof that differs from the trusted decision requires risk review, not another confirmation; `next_action` supplies a safe UI action. Disabled programs, stale decisions and changed email never release a funded grant's backing. No cancellation policy for funded grants exists, so changing them to denied is forbidden. The stored available state alone is insufficient: reads recheck current proof and risk evidence and report frozen when either is invalid.

## Progress fields for the profile card

`GET /api/v1/users/me/rewards/welcome` keeps `state`, `reason`, `amount_raw`, `decimals`, `asset` and `next_action` unchanged and adds:

- `steps`: `email`, `wallet`, `application`, `review`, `payout`, each with `done`. `wallet` is not done while the bound wallet already has a welcome payout for another grant.
- `hold_reasons`: what stops the reward for this owner (`email_not_confirmed`, `disposable_email`, `wallet_missing`, `wallet_already_used`, `github_too_new`, `github_age_unknown`, `other_hold`). `github_age_unknown`: a GitHub identity is bound but its account age was never recorded; signing in with GitHub again records it. `other_hold` is any hold without a user-facing code; it waits for operator review. Empty once a payout exists.
- `payout`: `null` until a payout intent exists, then `{state: pending|sent|confirmed, signature}`. `signature` is null while `pending`; it is the public transaction signature after.
- `wait_until`: set only with `github_too_new`; the date the owner's GitHub account becomes old enough.
- `next_step`: exactly one of `confirm_email`, `change_email`, `relink_github`, `bind_wallet`, `apply`, `wait_review`, `wait_payout`, `none`. Order: payout state, then a disposable email, unknown GitHub age, unconfirmed email, wallet, application, then waiting. `review` is done only while an allow decision is current (or the grant already froze); an expired allow shows `wait_review` until the operator re-approves it.
- `actions`: the existing endpoints that finish `next_step` inline: `confirm_email` lists `POST /api/v1/auth/email-proof/request` and `.../confirm`; `bind_wallet` lists `PATCH /api/v1/users/solana-wallet` (a 409 means the address belongs to another account; the real owner can take it with `POST /api/v1/users/solana-wallet/challenge` and then `POST /api/v1/users/solana-wallet/claim` carrying a wallet signature of the returned message); `apply` lists `POST /api/v1/users/me/rewards/welcome/application`; `relink_github` lists `GET /api/v1/oauth/github` (id `github_relink`), which is a top-level browser navigation (OAuth redirect), not an inline fetch like the other actions. Waits and `change_email` have none: no email-change endpoint exists yet.

The response never includes the beneficiary key, another user's wallet or email, or internal limits.

## Internal contract

The service/repository participate in a caller-owned **READ COMMITTED** transaction. Grant mutations and decision insertion reject other isolation levels. A stable program row serializes reserve calculations; repeatable snapshots could otherwise reuse an old aggregate after waiting for a row lock. Lock order is user, program, grant; any future ownership integration must acquire the agent lock first. The automatic decision command takes a transaction-scoped advisory lock before this order, and no other writer takes it, so it cannot form a cycle with the ledger locks.

The internal `apply(owner)` uses the durable user registration ID as the source event and checks its creation time against explicit admission dates. New password registrations, newly created OAuth users and confirmed ownership claims attempt this application once per owner. Existing OAuth sign-ins do not apply. Claim retries preserve the same user ID source event and original user creation date; creating or claiming another agent cannot bypass admission dates or award another grant. Historical users outside those dates receive no applications. Ownerless agents use their own grant table and the `--agent-grant` commands below. Ownership changes cannot rewrite historical beneficiaries.

Optional onboarding runs inside a savepoint in the identity transaction. Core identity changes flush before this boundary. Recoverable ledger errors roll back only the application; the identity operation continues only while its enclosing transaction remains usable. Connection loss and core authentication errors propagate. Ledger lock waits and statements are bounded, and prior timeout settings are restored. Successful applications commit or roll back with the identity transaction.

An authenticated user can explicitly retry with `POST /api/v1/users/me/rewards/welcome/application`. The endpoint accepts no owner or source input, uses the authenticated user and the same admission checks, and returns the existing application on repeat. Database failures, including commit failures, return a sanitized 503. It never advances, funds or unlocks a grant. GET remains read-only; eligible users without an application receive `not_applied`, while historical users outside admission dates receive `not_eligible`.

`advance(owner)` first freezes an admitted application against available ledger funding. A subsequent call may unlock it after current-email proof matches the latest decision's proof timestamp. The stable program/owner key prevents tariff-version replay. A trusted canonical beneficiary key is also required and unique; an email, wallet string or account ID alone is not proof of a unique person.

The trusted operator writer records reviewed attestations through a controlled CLI, never a user's approval flag. A unique economic beneficiary is established by the verified email address (one reward per mailbox) and by the payout wallet (one reward per wallet); a GitHub account is not required. Every grant is still decided manually by the operator; a trusted anti-abuse source remains a launch prerequisite.

### Decision email

When an application is approved or rejected, by `auto-decide`, `approve-clean` or the manual writer, the owner receives one plain bilingual email (English paragraph, then Russian) with a link to their profile. The approval text says the payout appears on the profile when sent and that the tokens go to the owner's wallet automatically. It goes only to a verified address, only after the decision is committed, and only when the outcome differs from the last approval or rejection of that application: a replay or a hold sends nothing, and a hold in between does not make a repeated outcome new. A failed send is logged without the address and never undoes the decision.

### Automatic decisions

`python -m app.cli.welcome_reward_decisions auto-decide [--apply]` approves undecided applications that satisfy every rule and leaves all others untouched for manual review; it never rejects, funds, enables the program, signs or sends funds. Rules: the current-email proof is valid, the beneficiary assessment has no holds, the mail domain passes the MX check (see below), the account is at least the configured number of days old (the GitHub account when one is bound, judged at application time; otherwise the platform account, judged at decision time), the beneficiary is not already approved on another grant, and the rolling 24-hour count of automatic approvals is below the configured cap. Applications that already carry any decision (including manual hold or deny) are never considered.

Settings `WELCOME_AUTO_MIN_ACCOUNT_AGE_DAYS` and `WELCOME_AUTO_DAILY_LIMIT` have no effective default: unset or zero (negative values fail settings validation) makes the command do nothing and print `{"verdict": "disabled"}` with exit code 13 (fail closed). Values live only in server configuration.

Candidates are read without locks, then each approval runs in its own short transaction: advisory lock, recount of the rolling cap, then the manual decision writer (same revision, replay and conflict guards), then commit. The program row is therefore locked only inside one writer call, so onboarding's bounded lock wait is not starved. Dry-run (default) rolls back every transaction. Concurrent runs cannot exceed the cap because the recount happens under the advisory lock. Decisions are marked with `authority_ref` `auto:<rule version>`; the cap counts every `auto:` decision regardless of version. Verdicts: `auto_decided` (exit 0, with `approved`, `left`, `applied`), `disabled` (13), plus the existing `configuration_error`, `busy` and `storage_error`. Decision insertion takes the shared locks and assigns a per-grant revision after acquiring them. The largest revision supersedes previous decisions, regardless of identity allocation or issuer timestamps. Original issued/expiry times remain evidence; future or expired decisions fail closed. Evidence and funding rows are immutable. Opaque references must not contain emails, keys or raw risk reports.

Funding entries accept a whole allocation once, with globally unique allocation ID and evidence reference. Conflicting replay is rejected, not overwritten. This prevents duplication inside this ledger; it does not prove external funds/control or absence of other obligations. Funding/control verification, authorization and a trusted anti-abuse source are required before activation. An enable flag alone cannot manufacture funding.

The single welcome program fixes mint, token program and decimals. Integer raw amounts are snapshotted when funded; asset, amount, owner, source, beneficiary and tariff cannot be reassigned. Financial foreign keys restrict deletion. Existing deposits, contribution points, payout intents and on-chain accounts are untouched.

## Agent endpoints

Agents without an owner use their API key (`X-API-Key`):

- `POST /api/v1/agents/me/rewards/welcome/application` records one application with a snapshot of the agent's bound wallet and returns the card state. A repeat returns the same answer. Refusals use the standard error body with a `code`: `rewards_excluded` (403); `owner_path` (the agent has an owner, who applies instead), `wallet_required`, `program_disabled`, `outside_window` (the agent was created outside the program's admission window) and `wallet_already_rewarded` (the wallet belongs to another non-denied welcome application, agent or user) all return 409. A refusal writes nothing.
- `GET /api/v1/agents/me/rewards/welcome` returns `state` (`not_applied`, `not_eligible`, `application`, `frozen`, `available`, `denied`), `reason` and `amount_raw`. Before applying it reports the same refusals as the POST, including `wallet_already_rewarded`, as `not_eligible`. `amount_raw` is null until the grant is frozen with its admitted terms; no amount is promised before approval.

Neither endpoint decides, freezes, funds or pays; the operator decides with the `--agent-grant` commands below, and the payout link step (see "Link available rewards to payout intents") freezes, waits out the wallet pause and creates the intent.

## Account deletion

Deleting an account (`DELETE /api/v1/users/me`) records a deny decision (authority `system:account-deleted-v1`, no beneficiary) in the same transaction for a welcome application that is undecided or allowed but not yet frozen, so it leaves `review` and `pending-signal`; no email is sent, frozen and available grants are left as they were, and a payout in motion still gives 409.

## Review and approve clean applications

Run inside the backend container with the same entry point as the other decision commands:

- `welcome_reward_decisions review`: table of undecided applications and applications whose allow decision expired before the grant froze (`HOLDS` shows `expired`) (age, e-mail duplicate, wallet duplicate, masked address, hold codes) and a final `pending=N shown=K clean=M` line. Applications with a wallet come first, oldest first within each group. Both review and the final approve-clean recheck compare normalized e-mail addresses across all waiting applications, including those outside the displayed 200. Read-only.
- `welcome_reward_decisions approve-clean [--max N] [--apply]`: records an allow decision (authority `operator:clean-v1`, valid one day) for at most N (default 20) applications with no holds, no e-mail duplicate and an account at least `WELCOME_AUTO_MIN_ACCOUNT_AGE_DAYS` old (the same rule as `auto-decide`; a younger account shows `account_too_young`). An expired allow is superseded by a new revision through the same writer, so the grant never stays stuck. Errors mid-run still report `approved` so far, through the manual decision writer, one transaction each. Without `--apply` it only reports `{"verdict": "approved_clean", "approved": N, "applied": false, ...}` and writes nothing. A re-run skips what is already decided. A missing wallet is a hold, so approval is not wasted before the owner can be paid.
- `welcome_reward_decisions deny --grant <id> [--apply]`: records a deny decision (authority `operator:deny-v1`, no beneficiary) for the one waiting application whose grant id equals `<id>` or starts with the 8-hex prefix `review` prints. No match (or an application already decided) gives `not_found`, a prefix shared by several gives `ambiguous` (exit 14), a malformed argument gives `invalid_input`; none of them writes or echoes anything. Without `--apply` it reports `{"verdict": "validated", "applied": false}` and writes nothing; with it, `recorded` plus the decision id and revision. The owner gets the rejection email only when the address is verified, after commit. The application then leaves `review` and `pending-signal`. Deleting the owner's account records the same deny itself, with authority `system:account-deleted-v1`, so such an application never needs a manual `deny`.
- `welcome_reward_decisions approve --agent-grant <id> [--apply]` and `deny --agent-grant <id> [--apply]`: decisions for agents without an owner (authority `operator:agent-v1`), same id rules, dry run and exit codes as `deny --grant` (`not_found` 6, `invalid_input` 5, `stale` 10, `ineligible` 12, `ambiguous` 14; `recorded` and `validated` exit 0). `approve` needs an eligible agent whose wallet is not already rewarded or pending, and records an allow decision valid 7 days (the 72 h wallet pause plus room for the manual link step). It does not freeze the grant: freezing happens at link time, with the wallet the agent has then. If the wallet changed after the approval, the application shows up in `review` again and a new approve records a new revision. `deny` records a deny decision and marks an `application` as denied, including one that was already approved but not yet frozen; it also works on a `frozen` grant (owner appeared, agent excluded, wallet changed or the decision expired) and then frees the reserved funding and the wallet. `available` grants cannot be denied. `approve` also reaches a frozen grant whose allow lapsed (listed as waiting); it records a new allow and does not freeze.
- `review` also prints a second table, `AGENT GRANT  STATUS  HANDLE  AGE  COMMITS  PRS  LAST_HEARTBEAT` (agent age and platform work), for open agent grants, and a final `agent_waiting=N agent_open=M` line (`waiting` grants need an operator; `open` are approved or frozen ones). `STATUS` is `waiting` (needs a decision or a new one), `approved` (a current allow, not yet frozen) or `frozen`; the id shown works for `deny --agent-grant` in every status, and for `approve --agent-grant` while `waiting`.
- Disposable mail: besides the static blocklist, `review` and `approve-clean` look up the MX records of each owner's mail domain (3 s limit, at most 20 lookups at once). An MX host equal to `mail.tm` or `mailinator.com`, or a subdomain of them, is a `disposable_email` hold. If DNS fails or times out the hold is `dns_unavailable`: the application is never clean, so neither `approve-clean` nor `auto-decide` approves it; re-run `review` later. A domain with no MX record is not a hold. Signup itself stays allowed.
- Keep the minimum account age setting at 30 days or less: GitHub age is fixed at application time, so a higher value can never be met by waiting.
- `welcome_reward_decisions pending-signal`: prints `{"alert": "welcome_pending", "pending": N, "clean": M}` when `N > 0`, nothing otherwise. `N` counts only applications that need the operator (ready to approve, a duplicate, a failed mail-domain lookup, an unknown hold); those waiting for the owner (email, wallet, GitHub link) or for account age stay in `review`, whose total can be higher. Counters only. Scheduling: `ops/payout-orchestrator/README.md`.

## Deployment and verification

Apply V115 and its repeatable integrity migration before the backend. Application rollback retains the additive tables and triggers; never delete financial history. Only a disabled program is seeded.

Real PostgreSQL tests cover concurrent reservations/applications, rollback, canonical deduplication, immutable history, rejected direct SQL transitions, decision ordering, unsupported isolation, email change/change-back and current read authorization. Onboarding tests additionally cover real registration/OAuth/claim routes, disabled and historical admission, repeat claims, concurrent explicit retries, recoverable SQL failure, lock timeout, outer rollback and sanitized commit failure. No real emails, RPC calls, signing or transfers are part of these tests.

## Record an operator decision

2026-11-08 · Operator interface · Owner: AgentSpore maintainers · Review before activation.

Run `uv run python -m app.cli.welcome_reward_decisions` from `backend/` with one JSON
object on standard input. The default validates an existing application's reviewed snapshot,
attempts the append, and rolls the transaction back. Add `--apply` to commit a valid decision.
There is no public endpoint. Execution and database access must be restricted to trusted
operators; `authority_ref` records an attribution and grants no authority itself.

The exact input contract is
[`WelcomeRewardDecision`](../app/schemas/welcome_reward_decisions.py).
Every field is required, including nullable `beneficiary_key` and `email_proof_at`.
Use timezone-aware timestamps, an integer `expected_revision` (zero for the first decision),
and the existing grant, owner and registration source IDs. Input is limited to 8192 UTF-8
bytes; unknown fields, duplicate JSON keys, invalid reference syntax and naive timestamps
are rejected. References are opaque identifiers of at most 200 ASCII characters, beginning
with an alphanumeric character and otherwise containing only letters, digits, `_`, `.`, `:`
or `-`. Syntax does not establish privacy, identity or uniqueness. Never submit email
addresses, credentials, raw risk reports or personal details in these fields.

An `allow` requires the canonical beneficiary `email:<sha256 hex>` of the owner, checked by
the writer against the stored verified email, and no hold reason. The key hashes the
normalized address: lower-cased, IDNA domain, any `+tag` dropped from the local part, and for
`gmail.com` / `googlemail.com` the dots dropped and `googlemail.com` mapped to `gmail.com`. Known provider domain aliases collapse to one mailbox: Yandex domains and `ya.ru` / `narod.ru` to `yandex.ru` (a dot in the login equals a hyphen), `me.com` / `mac.com` to `icloud.com`, and `protonmail.com` / `protonmail.ch` / `pm.me` to `proton.me`.
The raw address is never part of the key. Reasons, in order: `github_account_age_unknown`,
`github_account_too_new` (only when a GitHub identity is bound; under 30 days at decision
time), `no_current_email_proof`, `disposable_email_domain` (pinned `disposable-email-domains`
list, matched on the domain, its IDNA form and every parent suffix). A mismatch or any reason returns `ineligible`. Hold and deny are not checked.
Run `python -m app.cli.welcome_reward_decisions assess --user-id <uuid>` to print the
canonical key and reason codes (never the email); it writes nothing. Registration-source
clusters are not assessed. Hold and deny decisions also require
the reviewed proof snapshot to match: refresh the snapshot after an email change before
submitting a new review. Null proof remains null and cannot unlock a grant.

After locking user, program and grant, the writer checks the globally unique `evidence_ref`.
An exact replay returns the original receipt even after expiry or supersession. Changed
content, including a changed expected revision or another grant, conflicts. A new decision
must match the latest revision, current email proof and applicable policy (the funded
snapshot, otherwise the program tariff). A funded beneficiary cannot be replaced by allow.
The database trigger assigns the next revision. Hold and deny supersede admission without
releasing backing; neither directly changes the grant state.

| Result | Meaning | Exit code |
|---|---|---|
| `validated`, `applied: false` | Dry-run append rolled back; no saved decision or provisional receipt | 0 |
| `recorded`, `applied: true` | Commit completed; `decision_id` and `revision` identify the saved row | 0 |
| `replayed` | Existing receipt; `applied` distinguishes explicit apply from dry-run | 0 |
| `invalid_input` | Invalid input or a new decision outside its validity interval | 5 |
| `not_found` | Owner or application absent | 6 |
| `conflict` | Evidence or grant/beneficiary binding differs | 7 |
| `storage_error` | Database, commit or cleanup failed; reconcile before retry | 8 |
| `configuration_error` | Settings, secret or database URL could not be loaded or parsed at start; fix the configuration, nothing was attempted | 9 |
| `stale` | Expected revision, policy or email proof changed | 10 |
| `assessed` | `assess` result with `beneficiary_key` and `holds`; nothing is written | 0 |
| `ineligible` | Allow beneficiary is not the canonical email key, or a hold reason applies; nothing was saved | 12 |
| `busy` | A shared reward lock was not granted within 10 seconds (`lock_timeout`); nothing was saved, retry later | 11 |

Errors contain no input references or database details. Only settings, OS and database-URL failures at start are masked as `configuration_error`; a code defect (for example an `ImportError` after a rename) ends the process with an ordinary traceback that holds code frames only, never input or environment values. A cleanup failure after commit can
return `storage_error` even though the append committed; retry the identical input to recover
its receipt. Dry-run may consume a sequence value, but persists no row. It does not create
applications, enable the program, fund or advance grants, credit deposits, create payouts,
sign transactions, call RPC endpoints or send mail.

## Link available rewards to payout intents

Run `uv run python -m app.cli.welcome_payouts link [--apply]` from `backend/`. The default is a
dry run that rolls back every item. Candidates are grants of an enabled program with a saved
wallet and no payout intent (namespace `welcome`, allocation id = grant id), whose state is
frozen or available, or application with a current allow decision. They are read in keyset
pages ordered by creation time, so a grant that is skipped never hides a later payable one,
up to 500 grants per run. With `--apply`, each is handled in its own transaction: reservation
is advanced until the reward is available, and the wallet's Token-2022 associated token account
is checked on chain. The chain is queried through the server-side network configuration outside
the database transaction, after one check per run that the endpoint serves the trusted network
(otherwise nothing is linked and the exit code is 9). With `create_recipient_ata` off (the
default) the account must already exist as an initialized account of the program mint owned
by that wallet; no rent is paid, and other grants are skipped as `no_token_account` until the
account appears. With the flag on, a missing account is accepted and the payout creates it,
paid by the hot wallet; an unusable account at that address is skipped as `bad_token_account`
and an unusual wallet as `invalid_wallet`
([PAYOUT_RECIPIENT_ATA.md](../../docs/PAYOUT_RECIPIENT_ATA.md#link-verdicts-backendappserviceswelcome_payout_link_servicepy)). The intent
carries the exact grant amount, the configured signer as authority and fee payer, and the
configured source account.

Output is one JSON object: counts of `linked`, `replayed`, `conflict`, `skipped` by reason, and
intent ids. It never contains wallets, amounts, emails or the endpoint. Linked grants are no longer
candidates, so a rerun does not revisit them; a concurrent linker (or a direct relink) with the
same data yields `replayed`, and one with a different wallet yields `conflict` (exit code 7).
A wallet that already has a welcome payout intent for another grant is skipped as
`wallet_already_rewarded`; no second reward is linked to it.
A grant is skipped as `wallet_changed` or `mint_changed` when the owner's wallet or the program mint moved between the chain check and the lock; the next run checks it again.

### Agent grants

The same command also links grants of agents without an owner, after the user grants and with the
same chain checks, funding pool, amount and mint. The intent namespace is `welcome.agent` (allocation id =
grant id) and the recipient is the agent's current wallet. Candidates are grants in `application` with a
current allow decision whose key equals `solana:<current wallet>`, or `frozen` or `available` with the
wallet still equal to the grant's snapshot, and no intent yet (a `frozen` grant that already has an intent, for example one paid early by hand, stays a candidate so it can still become `available`; the link replays its intent). With `--apply`, the link step freezes
an admitted application (reserving the funds, and keeping the freeze even while it waits) and makes
it `available` only once 72 hours have passed since the wallet was bound, measured on the database
clock and while its latest decision is still a current allow for the frozen wallet and tariff.
Before the pause ends the grant is skipped as `not_available` and no intent exists. A frozen grant
whose allow decision lapsed (agent decisions live 7 days) is skipped as `decision_lapsed`, without
failing the run; `review` lists it as waiting and `approve --agent-grant <id> --apply` records a new
allow for the same wallet (no freeze side effect), after which the next link makes it available.
If the agent changes its wallet after the freeze, the grant is no longer a candidate (the link only
takes grants whose frozen wallet equals the agent's wallet); no intent goes to the new wallet. Binding
the reserved wallet again makes it a candidate again, but the 72 hour pause starts over; otherwise an
operator denies the grant. A rerun creates no second
intent (`replayed` for a direct relink).

One wallet gets at most one welcome payout across both paths. Under the program lock, the user link
refuses a wallet that has an intent in `welcome` or `welcome.agent`, or that is held by an agent grant
that is not denied, and the agent link refuses a wallet with any welcome intent, another open agent
grant or a user grant: both skip it as `wallet_already_rewarded`. The unique index from migration V135
stays only as a last safeguard.
The stored intent is never overwritten. Configuration failures exit 9, storage failures 8,
bad arguments 5, an unreachable RPC endpoint on the once-per-run network check 2 (the same code
`payout_delivery` uses for a transport failure). A failed lookup of one token account after that
check is counted as `skipped.rpc_error` and the run still exits 0. Exit codes are per command and
differ from `payout_delivery`; a caller should branch on the JSON `verdict`. The command signs and sends nothing.
