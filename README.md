# AI Study Weakness Analyser

A professional academic performance analytics web application built with **Python**, **Flask**, **Flask-SQLAlchemy**, **SQLite**, **Jinja2**, **Bootstrap 5**, **Chart.js**, **ReportLab**, and **Vanilla JavaScript**.

## Features
- **Authentication & Role-Based Access Control:** Secure password hashing, session management, Student & Admin roles, and strict per-student data isolation.
- **Subject, Topic & Assessment CRUD:** Cascading subject-topic selection, automatic percentage calculation, and strict input validation.
- **AI Weakness Detection Engine:** Classifies topics into Strong (`75–100%`), Average (`50–74%`), and Weak (`<50%`), detects repeatedly low-scoring topics, and flags declining vs. improving trends.
- **Personalized Recommendations & AI Study Assistant:** Priority-ordered study tips, simplified explanations, practice prompts, and optional server-side Google Gemini API integration.
- **Smart Study Planner & Progress Tracking:** Auto-schedules weak-topic revision sessions and tracks topic completion percentages.
- **Reports & Exports:** Interactive performance reports, ReportLab PDF export, and CSV assessment export.
- **Admin Dashboard:** Monitor student summaries, toggle account statuses, manage subjects/topics, and inspect system activity logs.

## Demo Accounts (Seeded Automatically)
- **Student:** `aarav@student.local` / `Student@123`
- **Student 2:** `maya@student.local` / `Student@123`
- **Admin:** `admin@studyai.local` / `Admin@123`

## Running on Windows (VS Code PowerShell)
```powershell
cd AI_Study_Weakness_Analyser
python -m pip install -r requirements.txt
$env:SECRET_KEY = "replace-with-secure-key"
# Optional Gemini API integration:
# $env:GEMINI_API_KEY = "your-google-gemini-api-key"
python app.py
```
Open `http://127.0.0.1:5000` in your browser.

## Running Automated Tests
```powershell
python -m pytest -v
```
