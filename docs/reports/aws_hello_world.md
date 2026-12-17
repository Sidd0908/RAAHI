# AWS hello-world deployment record (Phase 1)

Stack `raahi-dev` from [`infra/template.yaml`](../../infra/template.yaml), commit `753fd5b`. Deployed 18 Dec 2026, about 00:45 IST, with `sam deploy` from Person 1's laptop, signed in with `aws login` (no access keys).

| | Value |
|---|---|
| Region | `ap-southeast-2` (Sydney). New-style AWS accounts with an Indian address are placed here. |
| Account | ending 9099 (Person 1's AWS project) |
| Health URL | https://81h8j3f795.execute-api.ap-southeast-2.amazonaws.com/health |
| Function | `raahi-dev-evaluate-trips` (python3.12, arm64) |
| Schedule | EventBridge `rate(15 minutes)`, enabled |
| Tables | `raahi-dev-FogTrips`, `raahi-dev-FogStatusEvents`, `raahi-dev-FogAlerts` |
| Topic | `raahi-dev-alerts`, with one email subscription |

## Gate checks

| Check | Result | Evidence |
|---|---|---|
| SNS email subscription confirmed | PASS | Subscription has a real ARN, not `PendingConfirmation` |
| API Gateway → Lambda | PASS | `GET /health` returns HTTP 200 with `"status": "ok"` |
| Test alert email delivered | PASS | The first manual invoke published "RAAHI test alert", and the recipient confirmed it arrived |
| Once per IST day (idempotency) | PASS | A second invoke the same day returned `already_sent_today` and sent nothing |
| EventBridge schedule runs the function | PASS | The rule fired on its own at 01:00:22 IST, the function ran and correctly sent no second email |
| DynamoDB write | PASS | `raahi-dev-FogAlerts` has a `hello-world` row with `delivery_status: published` |

Phase 1 exit-gate item "Test alert email received" is met.

## Cost and teardown

At this scale the cost is close to zero: 96 small Lambda runs a day, on-demand DynamoDB and at most one email a day. To remove the stack: `sam delete --stack-name raahi-dev --region ap-southeast-2`.
