# Architecture

Shared document. Summary of the agreed design; details are filled in as decisions are made.

- One Python package (`backend/raahi`) holds all route, risk and recovery logic as plain, testable code. API and Lambda handlers are thin wrappers.
- The schedule and delay quantiles are precompiled into compact files so handlers do not parse the full CSVs at runtime.
- Frontend is React + TypeScript in `apps/web`.
- AWS core: S3, Lambda, API Gateway, EventBridge, CloudWatch, Amplify.
- Explanations are template-based first; any language model only rewrites verified output.
- The demo must run on static data if the railway or weather APIs are unavailable.
