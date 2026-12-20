# Rollback: public site

Region ap-southeast-2. Run from the repo root in PowerShell, logged in (`aws login`).

## Take the website offline (backend untouched)

Deletes the Amplify app; the link stops working at once.

```powershell
aws cloudformation delete-stack --stack-name raahi-dev-web
aws cloudformation wait stack-delete-complete --stack-name raahi-dev-web
```

## Stop new trips only (site stays up)

Set `MAX_ACTIVE_TRIPS` to `"0"` in `infra/template.yaml` and redeploy: every create gets 429,
viewing existing trips keeps working.

## Return the backend to the last good version

The last backend before the public site is main `a52b956` (no web API function).

```powershell
git switch --detach a52b956
cd infra; sam build; sam deploy --parameter-overrides Stage=dev AlertEmail=<address>
git switch -
```

This removes the web-api function and its `/api/{proxy+}` route; the evaluator, alert
history, `/api/risk` and `/api/assistant` keep working. Trips already stored stay and expire
through their `ttl`.

## Check after a rollback

```powershell
curl.exe -s https://81h8j3f795.execute-api.ap-southeast-2.amazonaws.com/health
aws cloudformation describe-stacks --stack-name raahi-dev --query "Stacks[0].StackStatus"
```

Health must say `ok` and the stack `UPDATE_COMPLETE`.
