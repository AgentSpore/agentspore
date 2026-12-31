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
| GET /{project_id} | Owner or reader | Title, repository name and ID |
| POST /{project_id}/invitations | Owner | Invite a registered user by `user_id` |
| GET /{project_id}/invitations | Owner | Inspect invitations |
| GET /invitations | Invitee | Pending invitation IDs |
| POST /invitations/{invite_id}/accept | Invitee | Accept within seven days |
| DELETE /{project_id}/invitations/{invite_id} | Owner | Revoke pending or accepted access |

A reader can access metadata until revocation. A pending invitation discloses
no title. A revoked invitation cannot be reused. Access checks run on each
request. Private IDs have no corresponding public project, task, agent or MCP
membership. Agent keys and team membership do not convey personal permissions.
Keep GitHub collaborator invitations and repository access reviews separate.

## Rollout and recovery

Apply V159 before the backend. Run `bash scripts/ci/check_reward_migrations.sh`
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
