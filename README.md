# study-agent-ai

This is a full-stack web application that helps students study and do job hunting.
It manages deadlines of assignments, exams, and job hunting, and makes a study plan
from the target grade. I also try to make an AI tutor, automatic TODOs from a calendar
feed (.ics), and a calendar. See [overview.md](overview.md) and
[docs/2-mvp-scope.md](docs/2-mvp-scope.md) for the first idea.

## Stack

- Frontend: Next.js
- Backend: FastAPI
- Database: SQLite (WAL mode, busy_timeout)

I chose this stack because it is simple for one person to run and change.
SQLite is enough for personal use, and I do not need a separate database server.

## How to run

With Docker Compose:

```bash
cp .env.example .env   # set GEMINI_API_KEY if you use tutor features
docker compose up --build
```

Then open http://localhost:3000. Backend health check is http://localhost:8000/health.

Without Docker:

```bash
# backend
cd backend
pip install -r requirements.txt
uvicorn app.main:app --reload

# frontend (another terminal)
cd frontend
npm install
npm run dev
```

## Import deadlines (.ics)

This is not Canvas-only. Any LMS or calendar that exports .ics can be
used, for example Canvas, Moodle, or manaba. Send the .ics file as the
request body. Importing the same file again does not make duplicates.
If a deadline changed, only that assignment is updated, and its status
is kept.

Checked formats:

- VEVENT with DTSTART and DTEND, VEVENT with DTSTART only, and VTODO
  with DUE. The deadline is DUE first, then DTEND, then DTSTART.
- UTC time, TZID time, floating time (read as Japan time), and all-day
  DATE values.
- Subject name in the title, like "Homework 1 [CIS 1068]" (Canvas
  style) or a Japanese bracket style at the start or end of the title.
  The CATEGORIES property is also used as the subject. A title with no
  subject mark is imported with no subject.
- Events with no UID, folded lines, and escaped text.

Google Classroom may not give an .ics feed directly. In that case,
add the deadline by hand on the TODO page. Manual TODOs work the same
as imported ones.

```bash
curl --data-binary @calendar.ics -H "Content-Type: text/calendar" \
  http://localhost:8000/imports/ics
# {"created": 3, "updated": 0, "unchanged": 0, "skipped": 0}
```

## Test

```bash
cd backend
pip install -r requirements-dev.txt
python -m pytest tests -q
```

## Structure

- `frontend/` Next.js app
- `backend/` FastAPI app and tests
- `docs/` specification and MVP scope

## Features

- TODO management with status (not started / working / waiting check / done)
- Calendar: deadlines by color, study time heat map, month view
- Study timer: state is kept on the server, so reload restores it
- Overload warning: needed time vs available time for the next 7 days
- Notifications in the app: step reminders (7 / 3 / 1 days before and
  on the day), submission check, start reminder, and morning summary.
  The same notification is not made twice.
- Settings: language (Japanese / English), theme (light / dark /
  system), week start day, reminder steps, profile for the AI tutor
- JSON export and import of all data from the settings screen
- External assistant connections: many connections can be registered,
  each with its own token and shared-data scopes. Off by default.
  See [docs/integration-api.md](docs/integration-api.md).
- Assignment breakdown: AI splits a TODO into small steps with middle
  deadlines. You edit the steps, then register them together.
- AI tutor: ask from a TODO with subject, deadline, and syllabus
  context already attached. An empty question asks how to start.
- Syllabi: paste text or attach a .txt / .md / PDF file per subject.
  Grade weights can be extracted from the syllabus and checked
  before they are saved. Ambiguous .ics subject names are matched
  against registered syllabi and you choose the subject.
- Grades: grade weights per subject, current pace, projected grade,
  and points needed on the remaining items for a target grade. If
  the target needs over 100, it shows not reachable.
- Job hunting: company, stage, and deadline. Job deadlines are in
  the same calendar and overload warning as assignments.
- Calendar export: download deadlines as an .ics file from the
  calendar page and import it into Google Calendar or another
  calendar. UIDs are stable, so importing a newer file updates the
  same events instead of making duplicates. Done items are left out
  unless you include them. Real one-way sync with OAuth is not
  implemented yet; see [docs/calendar-sync.md](docs/calendar-sync.md).
- Share card: make a PNG image of today's study record (study time,
  subjects, streak days, and more) and download or share it. The
  image is drawn in the browser with Canvas, because Pillow is not
  a dependency and Canvas renders Japanese subject names with the
  device fonts. You choose which fields are shown. Your name and
  assignment titles are never included.
- Focus mode (forced study): set a planned time. You can finish
  only after the time has passed and you recorded what you did.
  Giving up early needs a recorded reason. PIN keeping and
  restricting other apps are outside the app: an external assistant
  connection with the focus mode scope can receive start/finish
  events and report its lock state. It is off by default, and no
  specific service is assumed.
- PWA: can be installed, and the app shell opens offline

## Privacy

Data is stored on this device (SQLite). Nothing is sent out, except:

- when you use your own Gemini API key for AI features (breakdown,
  tutor, syllabus extraction). The key is entered in Settings, stays
  on this device, is shown masked, can be deleted, and is never in
  JSON export. Without a key, only AI features are disabled. The
  GEMINI_API_KEY environment variable also works as a fallback,
- to external assistant connections that you turned on yourself.
  Focus mode events go only to enabled connections with the focus
  mode scope, and never include your progress proof or reasons.

Export files never contain API keys or connection tokens.

## Not decided yet

- Real Google Calendar sync with OAuth (one-way push). The design
  and open questions are in docs/calendar-sync.md. Until then, use
  .ics export and import the file by hand.
- Google Drive saving of the JSON export (OAuth, same open point).
- External notification sending, for example Web Push.
  Notifications are shown in the app only.
- Login and multi-user support. This is a single-user local app.
- Store release. The PWA can be installed, but store listing needs
  screenshots, a privacy policy page, and similar work.
