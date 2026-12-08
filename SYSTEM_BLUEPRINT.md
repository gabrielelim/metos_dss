# MetOS System Blueprint

## 1. Purpose and Scope

MetOS is an operational dashboard for entering, reviewing, and analyzing hourly
synoptic observations for Kenya Meteorological Department stations. The intended
primary view is a Digital Form 737 matrix with station and region filters,
weather threshold highlighting, and a station-level meteogram.

This document describes the intended architecture reflected by the project
modules and the dashboard implementation in the initial Git commit. It also
records important differences in the current working tree, so this is not a
claim that the system is production-ready.

## 2. System Context

```mermaid
flowchart LR
    Tech[Technologist] -->|Manual observation| UI[Dash web application]
    Tech -->|Pasted METAR bulletin| UI
    Forecaster[Forecaster] -->|Review and filter| UI
    Admin[IT administrator] -->|Future user administration| UI
    UI --> Auth[Authentication and role policy]
    UI --> Parse[METAR parser]
    UI --> Store[Storage adapter]
    Auth --> Store
    Parse --> Store
    Store --> DB[(SQLite for local use<br/>PostgreSQL when DB_DSN is set)]
    DB -->|Observations by date| UI
```

## 3. Actors and Permissions

| Role | Intended capability |
| --- | --- |
| Technologist | Enter observations manually or paste METAR lines for parsing and saving. |
| Forecaster | View station observations, filter by region, and inspect meteograms. |
| IT administrator | Intended system administration role; user-management functions exist in the auth module but are not connected to a dashboard view. |

The role names and permission flags are defined in `src/metos/auth/rbac.py`.
The station catalogue and region groupings are static data in the dashboard
implementation.

## 4. Main Components

| Component | Responsibility |
| --- | --- |
| Dash dashboard | Login view, role-specific controls, 24-hour station matrix, regional filters, alert formatting, and Plotly meteogram. |
| Authentication and RBAC | Verify password hashes, map users to roles, and expose user administration helpers. |
| Ingestion and storage | Parse pasted METAR fields, upsert observation records, and fetch observations for a synoptic date. |
| Database | Store user accounts and observations in SQLite locally or PostgreSQL when configured. |

## 5. Primary Data Flows

### Manual observation

1. A technologist selects a station and UTC hour and enters weather fields.
2. The dashboard checks the user role before invoking the save operation.
3. The storage layer upserts the record using `(obs_date, obs_hour_utc, icao_code)` as its key.
4. The dashboard refreshes the selected date's matrix and station meteogram.

### METAR bulletin

1. A technologist opens the separate entry page and pastes one or more METAR lines.
2. The parser extracts the station, observation hour, wind, temperature/dewpoint,
   QNH, weather code, and a simplified cloud amount.
3. Newly entered METAR reports are saved in `kmd_metar_obs`.
4. Selecting METAR displays them in the matrix and station charts.

### Review

1. A user selects a UTC date, region, station, and METAR or SYNOP source.
2. The application loads the selected source for its matrix and station charts.
3. SYNOP includes imported reports and Form 737 records with distinct labels.
   Report timestamps and missing values are preserved; imported SYNOP station
   pressure is distinguished from QNH and sea-level pressure.

## 6. Data Model

### `kmd_meteogram_obs`

One record per station, synoptic date, and UTC hour. The composite primary key is
`(obs_date, obs_hour_utc, icao_code)`. Fields include dry-bulb temperature,
dewpoint, wind direction and speed, pressure, cloud oktas, present-weather code,
and `updated_at`. Saving an existing key replaces its measurement values.

### `metos_users`

One account per username, with full name, password hash, role, active flag, and
creation timestamp. Passwords are hashed with Werkzeug helpers; plaintext
passwords are not stored in this table.

### `kmd_metar_obs` and `kmd_synop_obs`

Imported reports use station and UTC observation time as keys. The METAR table
also stores newly pasted METAR reports. The SYNOP table contains imported SYNOP
observations; it is separate from manually entered `kmd_meteogram_obs` records.

The schema is created by application code when storage/auth functions are used;
there are not yet versioned database migrations or a separate station catalogue.

## 7. Runtime and Configuration

- Python 3.11 or newer; dependencies are declared in `pyproject.toml`.
- Local storage defaults to `data/metos_form737.db`.
- Set `DB_DSN` to select PostgreSQL; the value must be supplied through the
  runtime environment, not committed to source control.
- `.vscode/launch.json` is intended to launch
  `src/metos/dashboard/app.py` and optionally load `.env` for local development.
- The dashboard implementation runs on port `8050` in debug mode for local use.

## 8. Security and Reliability Requirements

1. Replace the built-in demonstration credentials before any shared deployment.
   Do not expose default passwords in the login screen or documentation.
2. Do not treat browser-held session data or displayed controls as an
   authorization boundary. Enforce roles on the server using authenticated,
   server-validated session state for every write and administrative action.
3. Keep `DB_DSN`, passwords, and other secrets outside Git. Restrict access to
   the local database file and operational observation data.
4. Use PostgreSQL and managed backups for shared/production use; SQLite is a
   local development fallback, not a multi-user deployment strategy.
5. Add input validation for station IDs, dates, ranges, and malformed METARs;
   record rejected input without storing partial or invalid observations.
6. Add audit records for observation changes and account administration.

## 9. Current Worktree Gaps

- The updated dashboard and Gunicorn dependency are uncommitted worktree
   changes. The dashboard imports and serves locally on port 8050; full browser
   workflow validation is still outstanding.
- The dashboard trusts role permissions returned in browser-side
   `dcc.Store` data for write and user-administration checks. Treat this as a
   prototype only; authorization must be based on server-validated identity and
   permissions before deployment.
- Default account passwords are defined in `src/metos/auth/rbac.py` and seeded
   into the database. Replace them before any shared deployment.
- `data/metos_form737.db` is local and untracked. `.gitignore` excludes SQLite
   databases and their journal files under `data/`; continue to keep operational
   data out of commits.
- User-management helpers exist in the auth module but are not surfaced in the
   current dashboard.
- The Hydromet weather-code monitor and monthly climate series are illustrative
   placeholders, not measured or verified products. The separate Hydromet
   measurements tab contains imported and manually entered values, which also
   require quality control. Flight categories are a
   simplified weather-code heuristic, not official aviation minima assessments.
- The METAR parser is a lightweight pattern-based parser, not a complete METAR
  specification implementation. Validate it against representative bulletins
  before operational use.
- Tests are not yet present for authentication, parsing, persistence, callbacks,
  or role enforcement.

## 10. Recommended Delivery Sequence

1. Run the dashboard through the configured launch target and verify login,
   role-specific views, observation entry, and chart refresh locally.
2. Add focused tests for METAR parsing, database upserts, login, and role-based
   writes; test both SQLite and PostgreSQL paths.
3. Move credentials and database configuration to environment-managed secrets;
   replace demo accounts and enforce server-side authorization.
4. Add schema migrations, audit history, database backups, and operational
   logging.
5. Deploy behind HTTPS with PostgreSQL, explicit environment configuration,
   health checks, and a documented backup/restore procedure.