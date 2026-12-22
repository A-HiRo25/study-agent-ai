# External assistant integration API

This app can share data with external assistants.
It is not made for one specific service.
Many connections can be registered.
Each connection has its own name, method, token, and scopes.
A new connection is off by default.
When a connection is off, no data is returned and no webhook is sent.

## Connection settings

These endpoints are used by the settings screen.

- `GET /integrations/connections` lists connections. Secrets are not included.
- `POST /integrations/connections` makes a connection.
  Body: `name`, `method` (`api`, `webhook`, or `both`), `scopes`, and `webhook_url` for webhook methods.
  The response includes the token once. For webhook methods, it also includes the webhook secret once.
  Save them at that time. They are not shown again.
- `PUT /integrations/connections/{id}` changes name, method, scopes, webhook URL, or `enabled`.
- `DELETE /integrations/connections/{id}` deletes the connection.
- `POST /integrations/connections/{id}/token` makes a new token. The old token stops working.
- `DELETE /integrations/connections/{id}/token` revokes the token.

## Scopes

- `deadlines`: assignment titles, due times, and statuses.
- `todo_status`: counts of assignments by status.
- `study_logs`: recent study records.
- `submission_check`: write back a submission check result.
- `focus_mode`: read the current focus session, receive focus
  events, and report the external lock state.

Only selected scopes are shared.

## Read data (API method)

Send the token in a header.

```bash
curl -H "X-Integration-Token: YOUR_TOKEN" http://localhost:8000/integrations/data
```

The response has one key per allowed scope.
A missing or wrong token returns 401.
A token of an off connection returns 401, the same as a wrong token.

## Write back a submission check

This needs the `submission_check` scope.

```bash
curl -X POST -H "X-Integration-Token: YOUR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"assignment_id": 1, "submitted": true}' \
  http://localhost:8000/integrations/submission-check
```

`submitted: true` marks the assignment done.
`submitted: false` does not change the status.

## Webhooks

For `webhook` and `both` methods, the app sends events to the registered URL.
Events are `deadline_approaching`, `submission_check`, `todo_status_changed`, `study_log_saved`, `focus_started`, `focus_completed`, and `focus_abandoned`. The focus events need the `focus_mode` scope.
An event is sent only when the connection is on and has the scope for that event.

The body is JSON: `{"event": "...", "id": "...", "sent_at": 0, "data": {...}}`.
The `X-Signature` header is `sha256=` plus the HMAC-SHA256 of the body.
The key is the webhook secret. Check it before you trust the event.
Reject a `sent_at` more than 5 minutes from your clock.
Ignore an `id` you have already seen.
The signature covers both fields, so replays can be detected.
Changing the webhook URL rotates the secret.
The new secret is returned once in the update response.

## Focus mode lock report

Forced study mode keeps its state and unlock rule in the app.
PIN keeping and restricting other apps are done on the external
side. With the `focus_mode` scope, the external side can report
whether it locked the device:

```bash
curl -X POST -H "X-Integration-Token: <token>" \
  -H "Content-Type: application/json" \
  -d '{"session_id": 1, "locked": true}' \
  http://localhost:8000/integrations/focus-lock
```

The app only records and shows this state. It does not change the
unlock rule. Focus event payloads contain only the session id,
planned minutes, start and end times, status, and assignment id.
Progress proof text and abandon reasons are never sent.

## Safety notes

Only the token hash is stored in the database.
Tokens and webhook secrets are never exported.
Turning a connection off or revoking its token works at once.
