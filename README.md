# CholoShare

CholoShare is a smart ride-pooling platform designed to connect passengers travelling along compatible routes with available drivers. It includes a Django REST API, React frontend, location and routing services, ride-pooling workflows, and administrative operations.

> **Project status:** The application is under active development. Successful real ride creation requires an administrator-configured, approved service-area boundary. Local development functionality should not be considered production readiness.

## Technology Stack

**Backend**
- Python
- Django 5.2
- Django REST Framework
- SimpleJWT with refresh-token rotation and blacklist support
- PostgreSQL 16
- Shapely for geographic operations

**Frontend**
- React 19
- Vite 8
- JavaScript
- Leaflet
- Regular CSS

**Location Services**
- OpenStreetMap
- Nominatim for geocoding
- OSRM for route previews

## Main Features

- Phone-based registration, OTP verification and login
- JWT authentication and refresh-token handling
- User profiles and account lifecycle management
- Driver vehicle registration and availability
- Location search, reverse geocoding and route previews
- Ride requests and fare estimates
- Ride-pool assignment and driver acceptance workflows
- Ride lifecycle and payment-related operations
- Passenger notifications
- Emergency reporting and complaint management
- Administrative user, driver, vehicle, ride and pool operations
- Service-area management, audit logs and security-event monitoring

Feature availability depends on configuration and implementation status. Registered API routes do not by themselves establish production readiness.

## Application Screenshots

### Login & Authentication

<p align="center">
  <img src="screenshots/login-authentication.jpeg" alt="CholoShare Login and Authentication" width="100%">
</p>

### Passenger Overview

<p align="center">
  <img src="screenshots/passenger-overview.jpeg" alt="Passenger Overview" width="100%">
</p>

### Request a Ride

<p align="center">
  <img src="screenshots/request-ride-1.jpeg" alt="Ride Request - Pickup and Destination" width="49%">
  <img src="screenshots/request-ride-2.jpeg" alt="Ride Request - Route and Fare" width="49%">
</p>

### Passenger Trips & History

<p align="center">
  <img src="screenshots/passenger-trips-history.jpeg" alt="Passenger Trips and History" width="100%">
</p>

### Admin Overview

<p align="center">
  <img src="screenshots/admin-overview.jpeg" alt="Admin Overview" width="100%">
</p>

### Driver Overview

<p align="center">
  <img src="screenshots/driver-overview.jpeg" alt="Driver Overview" width="100%">
</p>

### Driver Availability

<p align="center">
  <img src="screenshots/driver-availability.jpeg" alt="Driver Availability" width="100%">
</p>

## Repository Structure

```text
CholoShare/
├── 01_Documentation/
├── 02_ERD_Diagrams/
├── 03_Brand_Assets/
├── backend/
│   ├── accounts/
│   ├── adminops/
│   ├── api/
│   ├── locations/
│   ├── notifications/
│   ├── rides/
│   ├── safety/
│   ├── vehicles/
│   └── config/
├── docker/
│   └── postgres/
├── frontend/
│   ├── public/
│   └── src/
├── .env.example
├── .gitignore
├── docker-compose.yml
├── requirements.txt
└── README.md
```

## Requirements

- Python 3.11 or a compatible version
- Node.js and npm
- Docker Desktop with Docker Compose
- Git

## Local Development Setup

The following instructions use Windows PowerShell.

### 1. Clone the repository

```powershell
git clone <repository-url>
cd CholoShare
```

### 2. Configure environment variables

```powershell
Copy-Item .env.example .env
```

Edit `.env` and replace all placeholder credentials with unique local values.

Generate a Django secret key:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Never commit `.env` or real credentials.

### 3. Start PostgreSQL

Start Docker Desktop, then run:

```powershell
docker compose up -d db
```

The project uses PostgreSQL 16. The database port is bound to localhost. The example configuration uses port `5433`.

### 4. Set up the Python environment

```powershell
python -m venv venv
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
.\venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

### 5. Apply database migrations

The project separates the migration database role from the runtime application role.

Enable the migration role for the current PowerShell session:

```powershell
$env:DB_USE_MIGRATION_ROLE = "true"
```

Run migrations:

```powershell
python backend\manage.py migrate --noinput
```

Remove the temporary environment override:

```powershell
Remove-Item Env:DB_USE_MIGRATION_ROLE
```

### 6. Apply runtime database grants

After migrations have created the project tables:

```powershell
$settings = Get-Content -Raw .env | ConvertFrom-StringData
Get-Content -Raw docker\postgres\02-apply-runtime-grants.sql |
  docker compose exec -T db psql -v ON_ERROR_STOP=1 -U $settings.DB_MIGRATION_USER -d $settings.DB_NAME
```

The grant script applies the project's intended least-privilege permissions to the runtime database role.

Re-run the grant script after adding new database tables.

**Important:** The PostgreSQL initialization script runs only when a new data volume is initialized. Existing volumes are not automatically reinitialized.

## Run the Application

### Backend

From the repository root:

```powershell
python backend\manage.py runserver 127.0.0.1:8000
```

Backend: `http://127.0.0.1:8000/`

Django Admin: `http://127.0.0.1:8000/admin/`

### Frontend

Open another PowerShell terminal:

```powershell
Set-Location frontend
npm install
npm run dev
```

Frontend: `http://localhost:5173/`

Vite proxies requests under `/api` to Django at `http://127.0.0.1:8000`.

The backend API prefix is `/api/v1/`.

## Environment Configuration

The `.env.example` file contains the basic local configuration template.

| Variable | Purpose |
|---|---|
| `DJANGO_SECRET_KEY` | Django secret key |
| `DJANGO_DEBUG` | Debug mode |
| `DJANGO_ALLOWED_HOSTS` | Allowed host names |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | Trusted CSRF origins |
| `DJANGO_TIME_ZONE` | Application timezone |
| `DB_NAME` | PostgreSQL database name |
| `DB_HOST` | PostgreSQL host |
| `DB_PORT` | PostgreSQL port |
| `DB_MIGRATION_USER` | Migration role |
| `DB_MIGRATION_PASSWORD` | Migration role password |
| `DB_APP_USER` | Runtime application role |
| `DB_APP_PASSWORD` | Runtime role password |

Additional optional settings control OTP delivery, location providers, routing providers and matching behavior. Refer to `backend/config/settings.py` for supported setting names and defaults.

For production, use `DJANGO_DEBUG=False`, secure credentials, appropriate allowed hosts and trusted origins, and approved provider configurations.

## Location and Service-Area Configuration

Location search and route previews use backend-configured providers. Nominatim and OSRM endpoints, user-agent information and production approval settings must be configured according to provider policies.

Ride creation validates the configured service area. An administrator must configure an approved geographic boundary before real ride requests can be successfully created.

Do not use guessed or unapproved geographic boundaries in production.

## API Overview

The API uses the `/api/v1/` prefix.

| Area | Responsibilities |
|---|---|
| Authentication | Registration, OTP, login, refresh and logout |
| Profile and account | Profile updates, phone changes and account lifecycle |
| Vehicles | Driver vehicle registration |
| Driver availability | Online and offline status |
| Locations | Search, reverse geocoding, route preview and service area |
| Rides | Ride requests, fare estimates and ride lifecycle |
| Pools | Assignment, acceptance, rejection, history and location updates |
| Notifications | Notification listing and read status |
| Safety | Emergency reports and complaints |
| Administration | User, driver, vehicle, ride, pool and service-area management |

For detailed request and response specifications, consult `01_Documentation/`.

## Development Checks

Django system check:

```powershell
python backend\manage.py check
```

Check for missing migrations:

```powershell
python backend\manage.py makemigrations --check --dry-run
```

Check migration status:

```powershell
python backend\manage.py migrate --check
```

Frontend production build:

```powershell
Set-Location frontend
npm run build
```

Frontend lint:

```powershell
npm run lint
```

Django tests:

```powershell
Set-Location ..
python backend\manage.py test
```

Some database-dependent tests may require a PostgreSQL test database and appropriate database permissions.

## Project Documentation

The `01_Documentation/` directory contains product requirements, database architecture, API contracts, owner decision records and UI/UX specifications.

The Stage 2 API Contract Rev2 and Owner Decision Register Rev2 are marked as review drafts awaiting owner approval. They should not be interpreted as final approved specifications.

The `02_ERD_Diagrams/` directory contains reconciled database relationship diagrams.

## Security Notes

- Never commit `.env`, database passwords, API credentials or production secrets.
- Keep Django CSRF protection enabled.
- Use HTTPS and secure cookie settings in production.
- Use separate migration and runtime database roles.
- Configure production hosts, origins and location providers explicitly.
- Review permissions and access controls before deployment.

## Stopping Local Services

Stop PostgreSQL without deleting its persistent data volume:

```powershell
docker compose stop db
```

Stop the frontend and backend by terminating their development server processes in their respective terminals.