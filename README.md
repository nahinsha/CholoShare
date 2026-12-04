# CholoShare development setup

This repository contains the Stage 1 database implementation for Windows and VS Code.
The controlling Master Requirements closure, Stage 1 closure, corrected UI/UX Section 22,
and seven supplied ERDs define the implemented schema. Stage 1 adds database models,
migrations and integrity controls; it does not add API endpoints or frontend product flows.

## Stack and layout

- `venv/`: repository-level Python virtual environment.
- `backend/`: Django project configured for PostgreSQL, Django REST Framework, and JWT authentication support.
- `frontend/`: React + Vite JavaScript project with regular CSS files and a development proxy for `/api`.
- `docker-compose.yml`: local PostgreSQL 16 service.
- `docker/postgres/`: runtime role bootstrap and explicit least-privilege grant script.
- `backend/accounts.UserAccount`: phone-login custom user model configured before the first migration.
- `backend/verify_stage1.py`: read-only PostgreSQL catalog checks and rollback-only integrity smoke checks.
- `02_ERD_Diagrams/reconciled/`: Stage 1 reconciliation copies. The seven supplied PNGs remain unchanged.
- `.env.example`: local configuration template. Copy it to `.env`; never commit `.env` or real credentials.

The separate migration and runtime database roles follow the Stage 1 database architecture.
Routine Django connections use the runtime role. Set `DB_USE_MIGRATION_ROLE=true` only while
running schema migration commands. After migrations, apply the explicit table grants in
`docker/postgres/02-apply-runtime-grants.sql`; it is intentionally not an init script because
the project tables must exist first.

## One-time setup

Open the repository folder in VS Code. In PowerShell, from the repository root:

```powershell
Copy-Item .env.example .env
```

Edit `.env` and replace all three secret placeholders with unique local values. Generate a
Django secret with:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Start Docker Desktop, then create the database:

```powershell
docker compose up -d db
```

Activate the virtual environment and create the Stage 1 schema using the migration role:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
.\venv\Scripts\Activate.ps1
$env:DB_USE_MIGRATION_ROLE = "true"
python backend\manage.py migrate --noinput
Remove-Item Env:DB_USE_MIGRATION_ROLE
```

Apply the runtime grants after the schema exists:

```powershell
$settings = Get-Content -Raw .env | ConvertFrom-StringData
Get-Content -Raw docker\postgres\02-apply-runtime-grants.sql |
  docker compose exec -T db psql -v ON_ERROR_STOP=1 -U $settings.DB_MIGRATION_USER -d $settings.DB_NAME
```

This grants the runtime role `SELECT`, `INSERT`, and `UPDATE` on standard tables;
`DELETE` only on the six approved retention tables; and `SELECT`/`INSERT` only on
`admin_audit_log` and `ride_status_history`. Sequences receive `USAGE` and `SELECT`.
Re-run the grant script after adding schema tables.

The process-scoped policy command only applies to that PowerShell process. If you prefer not
to activate, use the venv interpreter directly instead:

```powershell
.\venv\Scripts\python.exe backend\manage.py migrate
```

For that direct command, set `$env:DB_USE_MIGRATION_ROLE = "true"` first and remove it afterward.
VS Code is configured to use `venv\Scripts\python.exe` as this workspace’s interpreter.

## Run locally

In one PowerShell terminal, from the repository root:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
.\venv\Scripts\Activate.ps1
python backend\manage.py runserver 127.0.0.1:8000
```

In another terminal:

```powershell
Set-Location frontend
npm run dev
```

Vite serves the frontend at `http://localhost:5173`. Requests under `/api` are proxied to
Django at `http://127.0.0.1:8000`. No API routes are defined yet.

To stop the database container:

```powershell
docker compose stop db
```

## Basic checks

```powershell
.\venv\Scripts\python.exe backend\manage.py check
.\venv\Scripts\python.exe backend\manage.py makemigrations --check --dry-run
.\venv\Scripts\python.exe backend\manage.py migrate --check
.\venv\Scripts\python.exe backend\verify_stage1.py
```

The verification script checks the 18 project tables, all 31 foreign keys and their
`ON DELETE RESTRICT` behavior, the nine composite foreign keys, required trigger/check
objects, and effective privileges as the runtime role. It uses a rolled-back transaction
for its write-path smoke checks.

`docker/postgres/01-create-runtime-role.sql` runs only when PostgreSQL initializes a new
data volume. Existing volumes use the migration and grant commands above; they are not
reinitialized. SimpleJWT refresh-token rotation and blacklist storage are configured, but
no token endpoints or other APIs are part of Stage 1.

The PostgreSQL service requires Docker Desktop with Docker Compose. `docker-compose.yml` uses
PostgreSQL 16 and binds only to the local machine. The SQL initialization script runs when the
database volume is first created.
