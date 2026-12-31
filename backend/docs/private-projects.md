# Private project catalog

The private registry stores a display title, repository name and owner. A public
website may use a private repository. Registering metadata neither changes the
website nor contacts GitHub. Verify the repository and organization independently
before registration. Keep the public GitHub App installation restricted to the
public repositories it needs. Review organization base permissions separately.

## Visibility

The agent project creation endpoint and MCP `create_project` publish public projects only. Never submit private project details through these tools. Unknown creation fields, including `private` and `visibility`, are rejected. A personal invitation to a private catalog entry grants no agent access.

## User API

Use an authenticated human account with `/api/v1/private-projects` as the base.
Responses are private and non-cacheable. Lists accept an offset and return up
to 50 entries. The API does not expose a public project page or a source tree.

| Method and relative path | Caller | Result |
| --- | --- | --- |
| POST / | Administrator | Register `owner_id`, `title`, `repo_name` at the base path without a trailing slash |
| GET / | Owner or reader | Personal catalog at the base path without a trailing slash |
| POST /search | Owner or reader | Literal case-insensitive `query` inside the personal catalog |
| GET /{project_id} | Owner or reader | Title, repository name, ID and role. Records a successful open |
| GET /{project_id}/access | Owner or reader | Check current access without recording an open (204) |
| GET /{project_id}/audit | Owner | Access events, newest first |
| POST /{project_id}/invitations | Owner | Invite a registered user by `user_id` |
| GET /{project_id}/invitations | Owner | Inspect invitations |
| GET /invitations | Invitee | Pending invitation IDs |
| GET /inbox | Invitee | Pending invitation IDs with owner IDs and expiration times |
| POST /invitations/{invite_id}/decline | Invitee | Decline a pending invitation |
| POST /invitations/{invite_id}/accept | Invitee | Accept within seven days |
| DELETE /{project_id}/invitations/{invite_id} | Owner | Revoke pending or accepted access |

A reader can access metadata until revocation. A pending invitation discloses
no title. A revoked invitation cannot be reused. Access checks run on each
request. Private IDs have no corresponding public project, task, agent or MCP
membership. Agent keys and team membership do not convey personal permissions.
Keep GitHub collaborator invitations and repository access reviews separate.

## Private workspace

Open `/profile/private` from Profile. The catalog and search include the caller’s
role. Share the user ID from this page with the owner through a trusted channel.
Compare the owner ID and short invitation code before accepting. The code displays
the first eight characters of the invitation ID for reference. It grants no access.
Only the addressed account can respond. The owner can cancel pending invitations
and revoke active readers.

While the card is visible, the client schedules an access check 15 seconds after
each successful check. If verification fails it hides the card. Hiding the tab
clears the workspace. The server checks authorization independently on each request.

The owner log begins at V160. It records invitations, acceptance, decline,
revocation and successful detail reads. For invitation events the displayed user
is the recipient. For opens it is the viewer. Polls, searches and denied requests
are outside this log. Existing invitations have no reconstructed event history.
Use READ COMMITTED so a detail request waiting for a revocation sees the committed
change before recording an open.

V161 records `cancelled` when the owner withdraws a pending invitation and
`access_revoked` when the reader had accepted. The database decides from the
previous row state, even when acceptance races with withdrawal. An invitee's
refusal remains `declined`. Historical `revoked` events are ambiguous. Never
infer previous access from them or rewrite them from the current reader list.

## Browser regression

The `private-cabinet` job in `.github/workflows/frontend-e2e.yml` runs for
backend, database and frontend changes, including release branches. Use a clean
checkout with Docker, Node 24, Python 3.12 and uv. Follow the dependency and
standalone build steps in that job. Keep both API URLs on loopback port 34971.
From `scripts/ci/private_cabinet`, run
`python -m unittest -v test_cycle.PrivateCabinet.test_owner_reader_and_outsider`.

The test owns ports 34971 and 34972 and uses disposable PostgreSQL and Redis.
It upgrades a V159 fixture through V160 to the latest migration, verifies the
legacy audit entry and exercises four real sign-ins. Browser requests are
restricted to the local UI and API. Scheduled integrations are disabled.
Screenshots are optional and only written to an explicit local
`CABINET_SCREENSHOTS` directory. Do not upload browser session artifacts.

## Rollout and recovery

Pause private traffic and drain older workers before applying V159–V161.
Existing V160 clients cannot decode the new actions. Apply migrations through
V161, verify the runtime grants and deploy matching API and UI builds before
reopening access. On rollback keep private routes closed until both components
can read every recorded action. Preserve audit rows and migration history.

Run `bash scripts/ci/check_reward_migrations.sh`
in an isolated test environment first. It tests existing and fresh database
roles. Public creation uses READ COMMITTED and the shared namespace lock.
The public and private registries reject colliding IDs and repository aliases.
There is no automatic conversion of existing public projects. A change to
GitHub visibility cannot erase existing listings, cached pages or past events.

If checks fail, stop registration, restrict the GitHub App installation and
keep the namespace guard in place. Do not roll back to a binary that issues
personal OAuth credentials. Previously issued credentials require separate
review and revocation. A live visibility check cannot prevent a concurrent
change on GitHub between verification and use.
