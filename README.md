# Paediatric Oncology Multidisciplinary Team (Pead MDT) System

A modern, high-density, compact clinical web application migrated from Microsoft Access to **Python & Django**.

Built specifically for Paediatric Oncology MDT case discussions, clinical staging, multimodality diagnostics (Hematology, Imaging, Pathology, Molecular), consensus documentation, and hospital reporting (Kidwai Memorial Institute of Oncology format).

---

## 1. Quick Start

### Development Server (Single Workstation)
Double-click `run_server.bat` or run in terminal:
```bash
python manage.py runserver 127.0.0.1:8000
```
Open **[http://127.0.0.1:8000/](http://127.0.0.1:8000/)** in any browser.
Note: For local development (`runserver`), set `DJANGO_DEBUG=True` in `.env` or leave Waitress (`run_production.bat`) to serve static assets cleanly.

### Hospital Multi-User Production Setup
For hospital LAN deployments supporting concurrent clinical staff (up to 1,000 concurrent users), configure PostgreSQL in `.env` and start via Waitress behind an HTTPS reverse proxy (IIS / Caddy / Nginx). See [DEPLOYMENT.md](DEPLOYMENT.md) and `.env.example`.

### User Credentials & Roles
User accounts and roles are managed in the **Users** console (`Admin` only) or via Django's `createsuperuser` / `changepassword` management commands. Do not use shared or hardcoded passwords in clinical environments.

---

## 2. Key Clinical Features

1. **Compact Clinical UI & Role-Based Access Control**:
   - Distinct workflows for Front Desk (registration/search), Nursing & Physics (clinical view & investigation entry), Residents (clinical prep, rescheduling with mandatory reason, draft consensus), Consultants / SubAdmins (clinical, rescheduling, consensus approval), and Administrators (full oversight, versioned post-approval overrides, user/lookup management, backups, exports, soft-delete archiving).
2. **Paediatric Age Engine**:
   - Formats paediatric ages across developmental thresholds: `< 30 days` (days), `< 1 year` (months), `1 to 4 years` (years & months), `5+ years` (years).
3. **Live Anthropometry & BSA / BMI Calculations**:
   - Auto-calculates Body Surface Area (BSA in $m^2$) using the Mosteller formula:
     $$\text{BSA} = \sqrt{\frac{\text{Height (cm)} \times \text{Weight (kg)}}{3600}}$$
   - Requires fresh height (`30–220 cm`) and weight (`0.5–200 kg`) entry per episode while showing the prior height and date as a reference hint.
4. **MDT Sequential ID Generator**:
   - Generates unique sequential IDs (`PEDYYYYNNNNNNN`) inside database transactions with unique constraints.
5. **Scheduling, Lock Deadlines & Post-Approval Versioning**:
   - Configurable weekly meeting day and lock deadline (`MDTDefaultSchedule.lock_time`), enforced on both clinical details and investigation forms.
   - Locked pre-meeting cases can be rescheduled by Consultants, SubAdmins, Residents, and Admins with a mandatory reason.
   - Approved MDT consensus records are immutable for regular users (new updates go through **Follow-up MDT**); Administrator overrides record full before/after `MDTConsensusVersion` snapshots.
6. **Live "Big Screen" MDT Meeting Presentation Mode**:
   - High-contrast layout for weekly multidisciplinary meetings with quorum tracking (`MDTConsensus.attendee_users` + word-boundary specialty rules).
7. **Authenticated Document / Scan Attachments**:
   - File upload (PDFs, radiology/pathology/molecular reports) served exclusively via an authenticated Django download view with path-traversal protection.
8. **Formal Printable Reports**:
   - Clinical Summary Sheet (`report_clinical_summary`) and Formal Full MDT Report (`report_mdt_full`).
9. **Backup, Restore & Smart Merge**:
   - ZIP archives with path-traversal validation (`_safe_media_target`), non-blocking post-commit auto-backups (`transaction.on_commit`), preservation of active user/session/audit tables on restore, and lookup FK remapping on Smart Merge.
10. **Automated Test Suite**:
    - Run unit and integration tests with:
      ```bash
      python manage.py test
      ```

---

## 3. Directory Layout

```
AG project - Pead MDT/
├── config/                  # Django project settings & URL routing
├── mdt/                     # Core clinical app
│   ├── models.py            # Patient, ClinicalDetails, MDTConsensus, 4 Investigations
│   ├── forms.py             # Crisp, compact forms & widgets
│   ├── views.py             # Dashboard, Search, Clinical, MDT, Live Screen, Reports
│   ├── services.py          # BSA/BMI, Age formatting, MDTID sequence, Audit logging
│   ├── tests.py             # Automated unit & integration tests
│   └── management/commands/ # import_access_data command
├── templates/               # Compact HTML templates
│   ├── base.html
│   ├── registration/login.html
│   └── mdt/                 # Dashboard, Patient Search, Forms, Live Screen, Reports
├── static/                  # CSS & JS
│   ├── css/compact_clinical.css
│   └── js/compact_clinical.js
├── media/                   # Uploaded investigation reports & images
├── manage.py
├── run_server.bat
├── run_production.bat
├── .env.example
├── DEPLOYMENT.md
└── db.sqlite3               # Local development database (use PostgreSQL in production)
```
