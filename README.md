# study-agent-ai

This is a full-stack web application that helps students study and do job hunting.
It manages deadlines of assignments, exams, and job hunting, and makes a study plan
from the target grade. I also try to make an AI tutor, automatic TODOs from Canvas
Calendar feed (.ics), and a calendar. See [overview.md](overview.md) and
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
