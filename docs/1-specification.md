# study-agent-ai Specification

December 22, 2026 / MVP target date is January 15, 2027 / Waiting for review

## Purpose

I will make a web application for managing deadlines of assignments, exams, and job hunting. It also makes a study plan from the target grade A, by calculating backward. I want to make it good enough to show as my achievement in job hunting.

A general LLM can answer questions, but it does not know my own deadlines and grade weights. It also does not send notifications by itself. This application keeps my personal data, sends notifications before deadlines, and saves study records. 
- It keeps Canvas deadlines, grade weights from syllabus, and job hunting schedule. So I do not need to explain every time.

- It sends notification when deadline is near. It also asks me to check if I already submitted it or not.

- It saves study records and current points. So it can calculate points I need for target grade correctly.

- Calculation of deadlines and points is done by a program. LLM is used only for breaking down assignments and explaining.

- In forced study mode, it locks the screen with a PIN during study time. Restricting other smartphone apps is done by a separate connection feature.

I will make the UI original and not copy any existing AI service. Connecting to external tools is just an optional setting, off by default.

## Features

### Features for MVP

- **Canvas .ics import**: It makes TODOs from deadlines automatically. Even if I import many times, same deadline is not registered twice.

- **TODO management**: It manages 4 states: not started, working, waiting for submission check, and done.

- **Calendar**: It shows deadlines, schedule, and study records in different colors.

- **Study timer**: It records study time with subject and assignment. Pomodoro style is also supported.

- **Reminder**: It sends notification 7 days before, 3 days before, 1 day before, and 3 hours before deadline. It does not notify for assignments already done. In the morning, it sends today's deadlines together. It also tells me about assignments that I have not started yet and may not finish in time.

- **Assignment breakdown**: It divides a big assignment into small subtasks, and sets a middle deadline for each.

- **Tutor from TODO**: I can ask questions with subject, deadline, and remaining time already passed to the tutor.

- **Overload warning**: It warns when estimated time of unfinished assignments is more than study time I can make.

### Features after MVP

- **Grade weight display**: It gets how much each assignment affects grade from syllabus, and shows it.

- **Grade A backward calculation**: It calculates points I need in remaining assignments and final exam to get target grade.

- **Job hunting management**: Job hunting deadlines (such as applications, tests, and interviews) are included in the same calendar and overload warning as assignments.

- **Google Calendar sync**: At first, only one-way sync from this application to Google Calendar.

- **Share card**: It makes an image of a study record, so I can post it to X or Studyplus.

- **Forced study mode**: It does app restriction and PIN lock. It can be unlocked only after the set time passes and I show my progress.

Snooze feature will not be made. For future candidates, I think about absence counter, check before submission, quiz generation, email draft for teachers, and collecting material for self-promotion in job hunting.

## Development steps

I make a branch for each feature and open a pull request. After checking, I merge it. Before opening a pull request, I operate the screen by myself and check it works.

Foundation

- PR-1 Project setup. Use Next.js, FastAPI, and SQLite. Docker Compose, CI, and README are also prepared in this step.

- PR-2 Basic database design. Make tables for subjects, assignments, study logs, and notifications.

Import and check deadlines

- PR-3 .ics import. Read an .ics file and update only the differences, so re-import does not make duplicates.

- PR-4 TODO management. Implement create, edit, and state change of TODO.

- PR-5 Calendar. Show deadlines, schedule, and days I studied.

Make reason to use every day

- PR-6 Study timer. Even if page is reloaded, measuring state comes back.

- PR-7 Overload warning. Calculate remaining assignment amount and free time.

- PR-8 Notification. Implement morning summary, step reminders, start reminder, and submission check. Same notification is not sent twice.

Use LLM

- PR-9 Assignment breakdown. Receive LLM answer in fixed format, and register subtasks together.

- PR-10 Tutor. Make it possible to start from TODO with context.

This is MVP range. Features working by January 15, 2027 are the MVP.

Expansion

- PR-11 Grade weight display and grade A backward calculation. Implement display of grade weights and calculation of points needed for grade A.

- PR-12 Job hunting management. Make it possible to manage job hunting deadlines.

- PR-13 Google Calendar sync. Implement one-way sync to Google Calendar.

- PR-14 Share card. Make it possible to generate an image of a study record.

- PR-15 Forced study mode. Inside application, implement lock, PIN, and progress check. Restriction of smartphone itself is implemented in connection feature.

## Completion conditions

For each feature, I decide standard of completion before making it.

| Feature | Completion condition |
|---|---|
| .ics import | Even if same file is imported twice, deadline is not registered twice. If deadline was changed, only changed part is updated. Time is reflected correctly in Japan time. |
| Notification | It does not send notification for assignments already done. Even if process runs twice by mistake, same notification is not sent twice. |
| Study timer | Even if the page is reloaded in the middle, the running timer and elapsed time come back. When stopped, only one record is saved. |
| Calendar | Deadlines, schedule, and study days can be distinguished. When I select an assignment, it moves to the assignment detail screen. |
| Assignment breakdown | It is output in a fixed format, and I can edit and register the subtasks together. If answer format is wrong, it retries or shows error. |
| Tutor | When opened from TODO, answer considering assignment and deadline is given even if I type nothing. |
| Grade A backward calculation | If total of weights is not 100%, it warns. Needed points are shown immediately. If needed points are over 100 (or over the max points), it shows "not reachable". |
| Overload warning | It warns when estimated time of unfinished assignments is more than study time I can make, and also shows shortage time per day. |
| Google Calendar sync | No matter how many times it syncs, duplicate events are not created. Change of deadline is also reflected. |
| Share card | Image with study time and number of done assignments can be saved. |
| Forced study mode | Before the set time passes, it cannot be unlocked without the PIN and showing progress. After the set time passes and I show my progress, it can be unlocked. |
| Job hunting management | Job hunting deadlines (such as applications, tests, and interviews) are included in the same calendar and overload warning as assignments. |

## How to show as achievement

- Put one architecture diagram in README, and write "why LLM alone was not enough".

- Write the technology choices and reasons briefly. For example, reason to choose SQLite, and reason to start Google Calendar sync from one-way.

- Make CI and test results visible.

- Prepare demo that can be used without login. Put fake timetable and deadlines in demo, so it can start from almost overloaded state.

- Prepare a 90-second video or GIF. Record from importing .ics, showing in calendar, checking overload warning, breaking down assignment, to asking tutor.

- Record quantitative results, like number of imported assignments and change of ratio submitted before deadline. A record of using it by myself is the most persuasive.

## Risks

Biggest risk is trying to make all features at same time. To avoid situation where each feature is half done and whole thing does not work, PR-10 is a must, and after that is later.

- **Limit of forced study mode**: Web application cannot stop use of other applications. Inside application, it is in charge of lock, PIN, and progress check. Restriction of smartphone itself is done by connection feature.

- **Variation of .ics format**: Timezone, line folding, subject name format, and ID change can be problems. I will test with real Canvas data.

- **Possibility notification does not arrive**: Web Push may not arrive depending on environment. I will choose one notification method that surely arrives.

- **Google review**: If published to general public, burden of OAuth review becomes big. The demo runs with test users only, or an .ics subscription URL is provided.

- **SQLite operation**: Use a Docker volume so data does not disappear. Set WAL mode and busy_timeout from the beginning.

## Undecided things

- Need to decide how to receive .ics. Candidates are file, URL subscription, and through secure storage.

- Need to decide where to send notification.

- Need to decide which environment to deploy, and how much to publish.

- Need to decide which of future candidates to implement.

Technology is Next.js, FastAPI, and SQLite. LLM is Gemini API, and use is limited to assignment breakdown and tutor. API key is managed by environment variable, and not included in repository.
