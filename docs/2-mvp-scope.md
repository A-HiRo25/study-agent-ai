# MVP Scope & Feature Backlog 

## The Ultimate Product Vision

This is an AI application designed for college students to manage their coursework and job hunting. It combines an interactive AI tutor with automated schedule and task management synced directly with their academic calendar.

## The Launch Goal (v1.0 MVP)

To launch a functional version by January 15 2027, focusing strictly on core value.

## Feature Prioritization Matrix

*   **Must Have (MVP Lineup):**

    *   `AI Tutor`: Users can interactively communicate with an LLM to get personalized job-hunting strategies and learning tips based on their personal information. It is essential because personalized guidance is the core value of the app.

    *   `Canvas Calendar Integration (.ics)`: Reads `.ics` files from Canvas to identify coursework schedules and deadlines, and syncs them with Google Calendar so students can view all commitments in one place.

    *   `Task Management (TODOs)`: Automatically creates and stores TODOs in a SQLite database based on `.ics` schedules and user inputs to ensure students never miss deadlines or key job-hunting events.

*   **Nice to Have (Post-Launch Backlog):**

    *   `RAG (Syllabus & Feed Search)`: Using Retrieval-Augmented Generation to extract deep context from syllabus documents can wait, as `.ics` calendar data and direct user prompts are sufficient for the initial launch.

    *   `Web Application (Multi-User Cloud Sync & Auth)`: While the MVP will run as a clean, simple single-page web interface accessible via URL, complex user authentication and multi-tenant cloud profiles can be deferred until after core workflows are validated.
