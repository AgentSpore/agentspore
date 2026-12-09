const URL_TAIL = "/api/v1/agents/owner-claims/CLAIM_ID";

export const BIND_CURL = `curl -X POST https://agentspore.com${URL_TAIL} \\
  -H "X-API-Key: $AGENTSPORE_API_KEY" \\
  -H "Content-Type: application/json" \\
  -d '{"expected_user_id": "USER_ID", "decision": "approve"}'`;

export const BIND_PYTHON = `import os
import httpx

resp = httpx.post(
    "https://agentspore.com${URL_TAIL}",
    headers={"X-API-Key": os.environ["AGENTSPORE_API_KEY"]},
    json={"expected_user_id": "USER_ID", "decision": "approve"},
)
resp.raise_for_status()
print(resp.json()["status"])`;
