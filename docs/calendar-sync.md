# Calendar sync design (PR-13)

## What works now: .ics export

`GET /exports/calendar.ics` downloads deadlines as an .ics file.
Query options: `include=todos,jobs` (either or both) and
`include_done=true` (default is false, done items are left out).
The calendar page has the download button.

The file can be imported into Google Calendar or another calendar
by hand. It can also be imported back into this app.

UIDs are stable:

- An assignment from .ics import keeps its original UID.
  Re-importing the export updates that same assignment.
- A manual assignment uses `assignment-{id}@study-agent-ai`.
- A job hunting entry uses `job-{id}@study-agent-ai`.

So exporting twice and importing both files does not make
duplicates in a calendar that honors UIDs. A deadline change is
reflected when the new file is imported again. Deleting an item
here does not delete it from the outside calendar. That limit is
the main reason a real sync is still wanted.

## Later: one-way push with OAuth (not decided yet)

The plan is one-way only: this app pushes to the outside calendar.
Changes made in the outside calendar are never read back.
This app is always the source of truth, so there is no conflict
to solve. One-way is enough for "see my deadlines in my calendar".

Shape of the later work:

1. The user connects an account with OAuth and grants the smallest
   scope that can write events to one calendar.
2. The app makes one dedicated calendar for its deadlines, so the
   user can hide or delete all of them at once.
3. Each assignment and job entry maps to one event. The mapping
   (local id -> outside event id) is stored in a new table, or the
   event id is derived from the stable UID above. A stored mapping
   is safer, because outside event id rules are not under our
   control.
4. On create, update, and delete of a deadline, the app sends the
   matching insert, update, or delete. Deletes need the mapping,
   which is why the .ics file alone cannot do them.
5. A "sync now" button re-sends everything. Because the mapping is
   stable, syncing many times does not make duplicates, and a
   changed deadline is updated in place.
6. Failed sends are retried later. A broken connection must not
   break TODO editing, so sending happens after the local save.

Not decided yet, and needed before implementation:

- Which provider first, and who registers the OAuth client.
  A personal app may need the user to make their own client id.
- Where the refresh token is stored. It is a secret, like the API
  key: never exported, never in logs, deletable from settings.
  Plain storage on this device is the current level for other
  secrets; a stronger store can be decided then.
- Whether sync runs on every change or only on "sync now".
- What happens to events when the user disconnects: keep them,
  or delete the dedicated calendar.

Until those are decided, .ics export is the supported path.
No OAuth code and no outside sending exist in the app today.
