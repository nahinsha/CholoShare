# CholoShare development setup

This repository contains the initial local development scaffold for Windows and VS Code.
The Master Requirements’ controlling Revision 5 closure and the Stage 1 database closure
addendum are the project references. This setup creates no business models, migrations,
API endpoints, or product flows.

## Stack and layout

- `venv/`: repository-level Python virtual environment.
- `backend/`: Django project configured for PostgreSQL, Django REST Framework, and JWT authentication support.
- `frontend/`: React + Vite JavaScript project with regular CSS files and a development proxy for `/api`.
- `docker-compose.yml`: local PostgreSQL 16 service.
- `docker/postgres/`: initialization script that creates the separate runtime database role and default table/sequence grants for the migration owner.
- `.env.example`: local configuration template. Copy it to `.env`; never commit `.env` or real credentials.

The separate migration and runtime database roles follow the Stage 1 database architecture.
Routine Django connections use the runtime role. Set `DB_USE_MIGRATION_ROLE=true` only while
running schema migration commands.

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

Activate the virtual environment and create Django’s built-in tables using the migration role:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
.\venv\Scripts\Activate.ps1
$env:DB_USE_MIGRATION_ROLE = "true"
python backend\manage.py migrate
Remove-Item Env:DB_USE_MIGRATION_ROLE
```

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
Set-Location frontend
npm run build
```

The PostgreSQL service requires Docker Desktop with Docker Compose. `docker-compose.yml` uses
PostgreSQL 16 and binds only to the local machine. The SQL initialization script runs when the
database volume is first created.
