# Car Rental System

CP317B - Group 03. Sprint 3 system.

## Current status

The prototype provides customer registration and sign-in, staff fleet management, vehicle search, reservations, customer rental history, online cancellation, staff daily rental monitoring with recorded returns, a manager utilization report with top-5 ranking and CSV export, and a manager revenue summary. Search excludes confirmed bookings that overlap the requested dates. Customers can review estimated costs, confirm a booking, cancel a future booking, and find every rental in their account. Online cancellation closes 24 hours before pickup. Staff can record a vehicle's return, which persists across restarts. All nine backlog stories (Sprints 1-3) are implemented and technically tested; Product Owner acceptance is pending.

## Stack

- Python 3.11 or newer (3.11.9 and 3.12 both used to verify this setup)
- FastAPI and Uvicorn for the backend/server
- Jinja2 HTML templates and plain CSS, with a small script for live search filtering
- SQLite through Python's built-in `sqlite3` module

No Node.js installation, external database account, or API key is needed.

## Run locally on Windows (PowerShell)

From the directory where you keep your projects:

```powershell
git clone https://github.com/Khaledkeki/CP317B-Project-Group3.git
cd CP317B-Project-Group3
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```

If you already have a local copy, open its folder and start with the virtual-environment step. Calling the virtual environment's Python directly avoids PowerShell activation-policy issues.

Open <http://127.0.0.1:8000>. Stop the server with Ctrl+C. Run the server commands from the repository root.

For subsequent sessions, only the final Uvicorn command is needed. Reinstall requirements when they change.

## Run locally on macOS/Linux

```sh
git clone https://github.com/Khaledkeki/CP317B-Project-Group3.git
cd CP317B-Project-Group3
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m uvicorn app.main:app --reload
```

## Verify the setup

With the server running:

1. Open <http://127.0.0.1:8000> and check that the home page loads with styling.
2. Open <http://127.0.0.1:8000/health>. Expected JSON: `{"status":"ok","database":"connected"}`. This endpoint runs a SQLite query.
3. Open <http://127.0.0.1:8000/docs> for the documented JSON endpoints. Most screens are server-rendered HTML and do not appear in the schema.
4. Confirm `data/car_rental.db` was created locally when the server started.

The server creates the `users`, `sessions`, `vehicles`, and `reservations` tables on startup without deleting existing data, and adds the `returned_at` column to an older `reservations` table in place. Registration always creates a customer; there is no public staff-role selector. Sign-out revokes the session in SQLite as well as clearing the cookie. Forms include CSRF protection; private responses use `Cache-Control: no-store`.

## Try registration and login

1. Visit <http://127.0.0.1:8000/register> and enter a name, email, username, and password. Use fictitious details for this prototype.
2. Passwords require at least 8 characters and at most 72 UTF-8 bytes (the bcrypt input limit). Usernames allow 3-30 letters, numbers, or underscores and are case-insensitive.
3. Sign in at <http://127.0.0.1:8000/login> using your username or email.
4. A customer lands on `/account`. `/staff` and `/api/staff/access` reject customer access.
5. Use Sign out to end the session. An expired session requires a fresh sign-in; activity does not extend the original 15-minute expiry.

## Try fleet management

1. Sign in with the local staff account and choose **Manage fleet**, or visit <http://127.0.0.1:8000/staff/fleet>.
2. Choose **Add vehicle**. Enter a unique fleet ID (for example `CAR-001`), vehicle name, branch, daily rate, type, category, seats, transmission, fuel, and operational status.
3. Choose **Edit details** to change a saved vehicle. Rates must be $0.01-$9,999.99 with no more than two decimal places; seats must be a whole number from 1 to 15.
4. Filter by branch or operational status: available, rented, or under repair.
5. Choose **Remove**, review the vehicle, and confirm **Remove from fleet**. **Keep vehicle** cancels the action. Removal keeps the record and hides it from the default active fleet list; select **Removed vehicles** to inspect retained records. Choose **Restore vehicle** to return a car to the fleet with its previous operational status. Fleet IDs are not reused.

Existing open edit forms cannot overwrite more recent changes: reload saved details if a conflict is reported. All fleet reads and writes require a current staff/manager session, and all writes require the form's CSRF token. No sample vehicles are added automatically to your development database.

Removal retains vehicle IDs for historical references. Existing reservation snapshots preserve their original vehicle name, branch, dates, and price.

## Try vehicle search

1. Add or restore a vehicle in staff fleet management and set its status to **Available**.
2. Open <http://127.0.0.1:8000/search>. Choose its branch and pickup/return dates and times, then select **Search cars**.
3. Filter by type, category, maximum daily rate, minimum seats, transmission, or fuel. Results update without a page reload after the first search. The form still works with JavaScript disabled.

Search shows cars marked Available by staff that have no overlapping confirmed reservation. Pickup times before the current minute in the server's local timezone are rejected. Adjacent intervals are permitted: a new pickup may start when the previous rental ends.

## Try a reservation

1. Search for an available car, then select **Select car**. Sign in as a customer if prompted.
2. Review the car, branch, dates, daily rate, charged days, and estimated total. Each started 24-hour period is charged as one day; calculations use local server time.
3. Select **Confirm reservation**. The server checks the saved rate and availability again, saves the booking, and shows its reference.
4. Open **My reservations** to see the booking. Search for the same dates to verify that car no longer appears.

Search and booking use local server time; timezone conversion and daylight-saving transitions are not modeled. The prototype collects no payment. Use fictitious data and coordinate before entering test bookings into a shared database.

## Try rental history and cancellation

- Sign in as a customer and open **My rentals** at [http://127.0.0.1:8000/account](http://127.0.0.1:8000/account). Bookings are grouped into current, upcoming, past, and cancelled, and completed rentals show when they were returned.
- Choose **Cancel** on an upcoming booking, review it, and confirm. The car's dates are released immediately and the booking moves to the cancelled group. Online cancellation closes 24 hours before pickup; each upcoming booking shows its deadline, and bookings inside the window show that cancellation is closed.

## Try daily rentals and the manager reports

- Sign in as staff and open **Daily rentals**, or visit [http://127.0.0.1:8000/staff/daily](http://127.0.0.1:8000/staff/daily). Pick a branch and date to see pickups, cars on rent, returns due, and returns already recorded. Choose **Record return** when a car comes back.
- Sign in as a manager and open **Utilization report**, or visit [http://127.0.0.1:8000/manager/reports/utilization](http://127.0.0.1:8000/manager/reports/utilization). Confirmed bookings are ranked by rental count for a branch and period, grouped by model, vehicle type, or category. The page opens on the top 5; choose **All** for the full ranking or **Export CSV** to download it.
- Choose the **Revenue summary** tab, or visit [http://127.0.0.1:8000/manager/reports/revenue](http://127.0.0.1:8000/manager/reports/revenue). Pick a branch, period, and daily or monthly totals to see revenue and booking counts. Cancelled bookings are excluded. Reports never show customer details.

## Load optional demo data

Every Sprint 2 page needs bookings to show anything useful. From the repository root:

```powershell
.\.venv\Scripts\python.exe -m app.dev_seed
```

On macOS/Linux use `.venv/bin/python` instead. This adds fictitious accounts, eight vehicles, and fourteen bookings to your local database. Sign in with `demo_customer`, `demo_customer2`, `demo_staff`, or `demo_manager`; the password is `demo-pass-123`.

The command refuses to run twice and never touches a database that already has the demo fleet. It is local demo data only: do not run it against a shared or real database.

## Create a staff or manager account locally

From a separate terminal in the repository root:

```powershell
.\.venv\Scripts\python.exe -m app.create_staff
```

The command prompts for details and a password without echoing the password. It creates one local prototype account only if that role does not already exist. Pass `--role manager` to provision a manager account, which is required to open the manager reports. Staff sign-in uses the same `/login` page and redirects to `/staff`. Account creation is a local administrative action, never a public registration option.

An initial staff account was provisioned on this development machine. Its generated credentials are in the ignored local file `data/staff-credentials.txt`. Each teammate's database is separate: use the command above on another machine. Do not commit or share the local credentials file publicly.

`data/session.key` is generated locally and persists across server restarts. It signs sessions and is excluded from Git. These settings are for local development; HTTPS deployments use secure cookies and require a deployment review before using real customer data.

## Run automated tests

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

On macOS/Linux, use `.venv/bin/python` instead. Tests use temporary databases and do not modify your local data. The suite has 15 authentication, 17 fleet, 9 search, 12 reservation, 11 Sprint 2 page, 26 Sprint 2 backend, and 9 Sprint 3 page checks (99 total). See the files in `docs/` for technical verification and pending Product Owner review.

If port 8000 is occupied, use `--port 8001` and open the equivalent URLs on port 8001.

## Folder structure

```text
app/
  __init__.py
  main.py                # Application factory, home, health, and startup
  accounts.py            # Registration/login pages and authorization dependencies
  auth.py                # Validation, hashing, and session operations
  create_staff.py        # Local staff/manager provisioning command
  fleet.py               # Vehicle validation, persistence, and record retention
  fleet_routes.py        # Staff-only inventory, add/edit, and removal pages
  search.py              # Search validation and vehicle filtering
  search_routes.py       # Search page
  reservations.py        # Pricing, booking transaction, cancellation, returns, and history
  reservation_routes.py  # Review, confirmation, receipt, and cancellation pages
  reports.py             # Daily rental monitoring and utilization report queries
  sprint2_routes.py      # Sprint 2 pages for history, cancellation, daily, and utilization (top 5, CSV)
  sprint3_routes.py      # Revenue summary page
  sprint3_placeholders.py # Revenue, CSV, and 24-hour cancellation helpers (backend to consolidate)
  database.py            # SQLite connections, schema, and column migration
  models.py              # Public user and vehicle models
  dev_seed.py            # Optional local demo data for every Sprint 2 page
  templates/             # Jinja2 pages for each screen
  static/                # CSS and the search filter script
    css/styles.css       # Responsive styles
data/                    # Local database, signing key, credentials; excluded from Git
tests/                   # Authentication, fleet, search, reservation, and Sprint 2 checks
docs/                    # Technical verification records and Sprint 2 screenshots
requirements.txt         # Pinned Python dependencies
requirements-dev.txt     # Additional test dependencies
.gitignore
README.md
```

## Sprint 1 scope

| Story | Feature | Points | Status |
| --- | --- | ---: | --- |
| AUTH-01 | Secure registration and login | 3 | Implemented; Product Owner review pending |
| UI-01 | Car search and filtering | 5 | Implemented; Product Owner review pending |
| UI-02 | Car reservations | 8 | Implemented; Product Owner review pending; payment deferred |
| ADMIN-01 | Fleet inventory management | 5 | Implemented; Product Owner review pending |

Source: the team's Milestone 2 product backlog. Further feature work requires review before implementation. Payment integration remains a scope decision to resolve with the Product Owner.

## Sprint 2 scope

| Story | Feature | Points | Status |
| --- | --- | ---: | --- |
| UI-03 | Customer rental history | 3 | Implemented; Product Owner review pending |
| UI-04 | Online cancellation | 5 | Implemented; Product Owner review pending |
| ADMIN-02 | Daily rental monitoring and returns | 5 | Implemented; Product Owner review pending |
| REP-01 | Vehicle utilization report | 5 | Implemented; Product Owner review pending |

Cancelled bookings release their dates and are excluded from reports. Returns are stored in SQLite, so they survive a restart.

## Sprint 3 scope

| Story | Feature | Points | Status |
| --- | --- | ---: | --- |
| ADMIN-02 | Recorded returns persisted in SQLite (Sprint 2 carry-over) | 3 | Implemented; Product Owner review pending |
| REP-01 | Top-5 ranking and CSV export | 5 | Implemented; PDF export carried over to final delivery |
| REP-02 | Revenue summary (daily and monthly, by branch) | 3 | Implemented; Product Owner review pending |
| UI-04 | 24-hour cancellation cutoff | 2 | Implemented; email notification carried over to final delivery |

Carried over to final delivery: payment tokenization and receipts (UI-02/UI-03, pending a Product Owner scope decision), cancellation emails (UI-04), PDF report export (REP-01), and automatic vehicle status changes at pickup and return.

## Team

| Member | Role |
| --- | --- |
| Sathursan Parangkunran | Product Owner; backend development |
| Khaled Ibrahim | Frontend Developer |
| Iffa Faisal | Quality Assurance Lead |
| Arushi Mishra | Requirements Engineer |

Keep `.venv/`, local database files, and secrets out of Git. Use fictitious data for the prototype.
