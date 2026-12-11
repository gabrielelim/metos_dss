# metos_dss

## Dashboard observations

The prototype includes a hydrologist account: `hydro_user` / `Hydro@2026`.
New users can sign up as technologists, hydrologists, or forecasters. Dagoretti
Corner (HKNC / WMO 63741) is the default station.

Select a UTC date, region, station, and observation source (SYNOP by default,
or METAR).
The Meteograms period selector defaults to the last 24 hours and offers 6 to
168 hours, plus a last-24-observations option. That option uses the newest 24
reports available in the preceding 7 days (or fewer when fewer are available).
For today's UTC date the window ends at the current time; for any other date it
ends at midnight after the selected date. The chart, summary cards and table
use the same selected reports, including reports from preceding dates.
The Observed values table shows the newest reports first and paginates after
20 rows; its columns can be sorted.
Meteograms and Aviation show the selected source's temperature, dewpoint, wind
and pressure at each report's actual UTC time. Meteograms offers PCHIP
(30-minute grid, the default), Plotly spline, and linear display lines.
The maximum gap to bridge defaults to 3 hours and can be set from 1 to 12
hours; longer gaps break the lines in all three modes. Actual reports remain
visible as markers, and no interpolated observations are added to the database
or table. WIS2 and technologist reports share the chart with distinct markers
and line styles. Axes automatically rescale on refresh. Each source and pressure
type is plotted separately. Aviation retains
its linear display lines. Wind speed is shown as grouped bars. Imported SYNOP and manual Form
737 observations remain separately identified in the SYNOP view; imported
station pressure and sea-level pressure are not labelled as QNH. The station
meteogram shows observed period extremes, paired temperature/dewpoint
spread, peak wind and the latest available pressure with its type. Its 15 and
20 kt wind lines are visual references, not station-specific operational limits.
The Forecasters Desk uses the same source selector for its station matrix. The
recorded station-hours count reflects populated station/hour cells for the
selected UTC date, region and source. Stations without an ICAO code use their
WMO number as the dashboard identifier.
Hydromet weather-code monitor is illustrative, not measured precipitation;
measured rainfall and water levels appear in a separate Hydromet tab. Climate
Analysis remains illustrative. Observation views refresh every minute while
the page is open.
The station picker keeps the full catalogue and brings stations with WIS2
observations from the last 24 hours to the top, with their latest observation
time shown. The Hydromet station picker likewise keeps its full catalogue and
brings stations with measured rainfall or water-level observations from the
last 7 days to the top, showing the latest observation date or time.

## Hydromet station and basin database

Install the project and run the dashboard from the repository root. Opening
Hydromet automatically initializes its catalogue and imports `Year2026.csv`
once per database. `DB_DSN` selects PostgreSQL; otherwise the local SQLite
database is `data/metos_form737.db`. The database user needs permission to
create tables and read, insert, update and delete hydromet records. On a
shared deployment, use persistent PostgreSQL storage and backups.

The **Basin rainfall** tab shows the Tana, Mara and Yala whole-basin polygons
and CSV catalogue gauges. It generates Thiessen weights in a local equal-area
projection, separately for each basin; gauges outside the supplied polygons
and the duplicate, unverified dashboard catalogue are excluded. Review
coordinates and boundaries before using the results operationally.
The existing left navigation provides access to the other MetOS services.
The basin overview includes rainfall, outlet stage and discharge, rainfall-based
flood status, official warning and gauge coverage cards. Outlet stage and
discharge remain unavailable until verified outlet mappings and discharge
sources are configured; existing water-level entries are not assumed to be
outlet observations. For Tana, signed-in hydrologists and technologists may
enter a measured discharge, gauge identifier and UTC time for the top-bar date.
The card shows the latest reported Tana reading for that day, with its gauge
and time; it does not assert that the gauge is a verified outlet. Entries are
stored in `basin_discharge` and duplicate gauge/time entries are rejected.
The warning card remains unavailable until an official
warning feed is connected. The flood status is a preliminary rainfall-only
threshold indicator, not a combined stage assessment or an issued warning.

Enter an hourly accumulation with its **ending** date and hour in UTC; an
entry at 00:00 belongs to the preceding UTC day. Active hydrologists and
technologists can enter hourly observations using a signed server session.
Duplicates are rejected. The top-bar date selects the UTC calendar day shown.
Each hourly mean uses the available gauges' Thiessen weights, renormalized
over reporting gauges. The daily total is the sum of available hourly means,
and the peak is the largest available gauge total. Missing hours are not zero;
totals and threshold indicators can be incomplete. Coverage counts gauges
with at least one reading and separately shows how many have all 24 hours.
The 15/30/50 mm thresholds are preliminary indicators, not issued flood
warnings. Daily CSV values and weather-code estimates are never mixed with
these hourly readings.

Calculations are performed on database reads, including after a manual save,
the **Sync DB** button, and the dashboard's 60-second refresh. The hourly
table is `basin_hourly_rainfall`; external writers must use canonical UTC
hour-ending timestamps such as `2026-01-01T01:00:00+00:00`, nonnegative finite
millimetres, and a catalogue gauge identity. The basin tables use portable SQL
and GeoJSON, not PostGIS or a TimescaleDB hypertable. TAHMO sync is not
configured.

The **IMERG satellite estimates** section uses NASA Earthdata Login and GES
DISC's `GPM_3IMERGHHE` V07 Early Run. Configure `EARTHDATA_TOKEN` (recommended)
or both `EARTHDATA_USERNAME` and `EARTHDATA_PASSWORD` in the **server**
environment/secrets; never put Earthdata credentials in the dashboard or Git.
The user must first register for Earthdata Login and authorize NASA GES DISC
applications. Use `earthaccess`'s environment authentication; credentials
are not persisted to `.netrc`.

Click **Sync IMERG · Earthdata** for the selected basin and top-bar UTC day.
The sync searches NASA's Common Metadata Repository, streams only the requested
basin bounding-box grid from GES DISC, and stores the result in
`basin_imerg_3hourly`. The Early Run is near-real-time, typically published
about four hours after observation. NASA's half-hour `precipitation` rate
(mm/hour) is converted to depth and accumulated into eight 3-hour estimates.
Each basin mean uses valid IMERG grid-cell centers within its polygon, weighted
by the cosine of latitude. A 3-hour estimate is left missing unless all six
half-hour samples are available; a partial sync retains previously cached
complete periods. The IMERG KPI sums available periods and clearly labels
partial days. The chart keeps satellite estimates separate from gauge measurements.
This is a preliminary gridded estimate, not a flood warning or a substitute for
reviewing source quality and coverage. See the [NASA GPM IMERG Early V07
catalog entry](https://www.earthdata.nasa.gov/data/catalog/ges-disc-gpm-3imerghhe-07).

After changing station coordinates or basin boundaries, refresh both catalogues:

```sh
python -m metos.ingestion.hydromet
python -m metos.ingestion.basin_rainfall
```

The second command regenerates geometries and weights transactionally without
deleting hourly observations or changing configured basin thresholds.

The **Rainfall & water level** tab lets users select a catalogue station and
the UTC date in the top bar, view daily rainfall and water-level readings,
and enter observations. Water levels are in metres relative to the required
user-supplied gauge reference or datum and have an HH:MM UTC observation time.
No water-level data is supplied initially. One rainfall value per station and
date, and one water-level value per station and time, are allowed; duplicates
are rejected, not overwritten.

The CSV is interpreted as millimetres of daily rainfall: `Day1` is 1 January
2026; empty cells, `-`, and `9999` are missing. Zeros are valid values. CSV
and dashboard stations remain separate records, even when names match.
The source is stored with each observation; no observation time or rainfall
accumulation window is inferred for the CSV beyond its stated day.

Hydrologist sign-in and a server session are required for entry. Set a strong,
random `METOS_SESSION_SECRET` in the dashboard environment, shared by all
workers and kept out of Git; users must sign in again after it is configured
or changed. Without it, viewing works but saving is disabled. Use HTTPS and
replace the prototype default passwords before any shared deployment. Other
existing dashboard actions still use prototype browser-side authorization.

To explicitly refresh after changing the CSV or basin files, run:

```sh
python -m metos.ingestion.hydromet
```

The refresh replaces generated basin mappings, updates station metadata, and
imports missing CSV rainfall records without overwriting existing observations.
Stations removed from the inputs are retained so existing observations are not
deleted. It does not update existing rainfall values from the CSV.

The catalogue includes named stations and WGS84 coordinates from
`data/Year2026.csv` and the Form 737 dashboard stations as separate records.
Dashboard coordinates are copied only for case-insensitive exact-name matches
and marked `unverified exact-name CSV match`; verify station identity and
coordinates before operational use. Other dashboard stations have no
coordinates. The pre-existing dashboard basin labels are not treated as verified
spatial assignments.

Point-in-polygon matches use the Tana, Mara and Yala shapefiles in `BASINS/`.
Tana sub-basin codes are `BASIN_2`, Mara codes are `HYBAS_ID` (with names
where supplied by the Upper Mara, Lower Mara and Talek layers), and Yala codes
are `BASIN_1`. A Tana station inside the basin but outside its sub-basin
polygons has an empty sub-basin code. A station on a shared boundary may have
multiple matches. Stations outside the supplied polygons or without coordinates
have no mapping; this does not imply they are outside every basin.

For example, find mapped and unmapped stations with:

```sql
SELECT s.source, s.station_id, s.name, s.coordinate_source,
       b.basin, b.subbasin_code, b.subbasin_name, b.boundary_source
FROM hydromet_stations s
LEFT JOIN hydromet_station_basins b
  ON b.station_source = s.source AND b.station_id = s.station_id
ORDER BY s.source, s.name, b.basin, b.subbasin_code;
```

Technologists sign in and use the separate Technologist Entry page. Manual Form
737 observations appear under SYNOP; newly pasted METAR reports appear under
METAR. The **Decode SYNOP** tab accepts one land report beginning with `AAXX`
or a station report beginning with its five-digit WMO number. For complete
METAR (`DDHHMMZ`) and SYNOP (`YYGGiw`) timestamps, the report supplies its UTC
day and time while the selected UTC date supplies the month and year. For a
station-only SYNOP report, select its UTC hour and wind indicator (estimated or
measured, in m/s or knots); these complete its missing header. Decode and
review the preview, then save. The WMO station
must be in the dashboard list and the report day must match the selected date.
The decoder supports a subset of FM-12 fields; missing or unsupported values are
not inferred. Review values against the original report before operational use.
Saved reports appear as Technologist SYNOP in the SYNOP view. Saving does not
replace a report already stored for the same station and time, and WIS2 does
not replace saved technologist SYNOP reports. Existing Form 737 records are
unaffected. Because imported SYNOP reports share a station/time key, the chart
cannot compare both imported reports at the same time if one was rejected.

To load the supplied Dagoretti Corner reports for 9–10 December 2026 into
`kmd_synop_obs`, run `python -m metos.ingestion.seed_dagoretti_synop`. The
command uses `DB_DSN` when configured, otherwise the local SQLite database. It
is safe to rerun; reports already stored for the same station and UTC time are
preserved.

The decoder uses `pymetdecoder` by UK Research and Innovation, British Antarctic
Survey, under the [Open Government Licence v3.0](https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/).
Authentication uses database-backed accounts; self-registration is available
for technologist, hydrologist, and forecaster roles. Set `METOS_SESSION_SECRET`
to a persistent secret on shared deployments.
Historical pasted METARs saved by older versions cannot be distinguished
from Form 737 entries. The app's `DB_DSN` must point to the same PostgreSQL
database as the importers. A missing import table or no reports for the selected
date is shown as no data; the SYNOP importer must run before imported SYNOP data
can appear.

## Importing WIS2 SYNOP observations

The WIS2 subscriber listens to the public NOAA/Met Office Global Cache and
imports BUFR observations for the dashboard's Kenya and Tanzania stations into
`kmd_synop_obs`. It uses the dashboard's existing WMO station numbers and
standard WIGOS identifiers (`0-20000-0-<WMO number>`). Other identifiers and
stations are not imported. Available reports depend on what providers publish.
This is a live feed, not a historical backfill. Imported reports are shown in
the SYNOP observation views and Forecasters Desk.
WIS2 reports are labeled **WIS2 SYNOP**. Decoded reports awaiting a database
write appear as **WIS2 SYNOP · pending save**, and are retried by the dashboard
watchdog every 60 seconds. If the database cannot be read, the SYNOP view shows
the cached pending reports and a warning; saved reports are unavailable until
the database recovers. The brief save-status summary counts only recently
committed reports.
Decoded reports are queued in `data/wis2_pending.db` before acknowledgement;
set `METOS_WIS2_PENDING_PATH` to place this SQLite cache on persistent local
storage. The dashboard and its listener must use the same path. It survives
process restarts only if that storage survives, and is not shared across hosts.
Unsaved entries remain until saved or superseded by a protected technologist
report, so monitor available disk space. A crash
after a database commit but before queue removal can produce a repeated detection
alert on retry.
After a dashboard page opens, the asynchronous
watchdog starts a five-minute background listener if no listener status exists,
the listener has failed, or no WIS2 observation has been saved for five
minutes. In addition, it starts a listener at 00:00, 03:00, 06:00, 09:00,
12:00, 15:00, and 18:00 UTC (03:00, 06:00, 09:00, 12:00, 15:00, 18:00, and
21:00 EAT), even if a recent observation was saved. The watchdog checks every
60 seconds, so scheduled starts may occur up to a minute after the listed
time. Signed-in
technologists and hydrologists can also use **Run WIS2 import now** to start a
listener immediately. New observations are displayed on the dashboard's next
60-second refresh. The watchdog retries pending entries after a dashboard page
has started it. No GitHub token or Actions workflow is
required for WIS2.

Run a single dashboard server process/worker so its in-process lock prevents
duplicate listeners. The server needs outbound TLS access to the broker on
port 8883 and the cache over HTTPS. Observations published while the listener
is offline may be missed; delivery depends on the broker's QoS and session
retention.

The watchdog marks the listener stale when no observation has been saved for
five minutes and retries failed or stale listeners while the dashboard process
is running. It cannot run when the dashboard process is stopped. A visible
alert is recorded for each decoded SYNOP detection at a configured dashboard
station, even if a technologist's report prevents an overwrite. The dashboard
summarizes the newest 50 detections for two minutes, refreshing notices every
five seconds; viewers can also dismiss them without affecting others. Import
button messages disappear after two minutes. Detections are retained in the database with no automatic cleanup,
so operators should manage storage according to their retention policy. The
watchdog records only detections processed after this feature is deployed; it
cannot backfill missed or previously received notifications.

The app's `DB_DSN` must point to the same database used by the dashboard. The
database user must be able to create and update `kmd_synop_obs`,
`wis2_save_status`, `wis2_watchdog`, and `wis2_detections`; the dashboard also
needs read access to the latter three tables.

For a listener independent of dashboard traffic, install the project
dependencies and run it under a service supervisor:

```sh
python -m metos.ingestion.wis2_synop
```

Set `DB_DSN` to the same PostgreSQL database used by the app, or run from the
same working directory as the app to use its SQLite database. The database user
must be able to create and update `kmd_synop_obs`, `wis2_save_status`,
`wis2_watchdog`, and `wis2_detections`; the dashboard database user needs
read access to the latter three tables. The host needs outbound TLS
access to the broker on port 8883 and the cache over HTTPS. Public broker
credentials are used; no private wis2box is required.

Run the subscriber under a service supervisor that restarts it after failures.
It logs failures rather than silently discarding them. A stable, unique
`--client-id` is needed for each subscriber; the broker's QoS and session
retention determine whether messages can be recovered after downtime.
`--broker` and `--cache-host` can be set for another trusted WIS2 broker and
HTTPS cache. Only canonical or update BUFR links on the specified cache host are accepted,
and redirects are rejected. BUFR data are stored as decoded observations:
`raw_synop` and precipitation are left empty because the feed is not raw FM-12
text and precipitation reporting periods vary.

### Optional pywis-pubsub listener

The separate listener uses `wis2_synop.yml` and the WMO `pywis-pubsub` client.
It requires Python 3.12 or newer. It does not replace the dashboard-managed listener.
Install and try it without writing files or database records:

```sh
python -m pip install '.[pywis]'
python -m metos.ingestion.pywis_synop --config wis2_synop.yml --duration-seconds 180 --dry-run
```

Omit `--dry-run` to save decoded reports to the dashboard database and matching
BUFR files to `wis2_downloads/`. Set `DB_DSN` to the dashboard database; without
it, the listener uses a local SQLite database. The config subscribes globally
and filters by decoded station identifier, including reports without a WIGOS
identifier in the notification. It never replaces technologist SYNOP entries.
The listener is live-only, uses a clean MQTT session and can miss reports while
offline. The default cache host is trusted explicitly; other hosts and redirects
are rejected. The config uses NOAA's cache broker rather than its global broker
because the global broker also advertises URLs on other hosts, which are not
downloaded. Stored BUFR files consume disk space and must be managed by the
operator. No additional long-running service is started automatically.

## Scheduled Wyoming upper-air imports

The GitHub Actions workflow imports Nairobi/Dagoretti soundings daily at 06:00 UTC,
covering the previous three completed UTC days at 00Z and 12Z. Existing levels
are updated on re-import. Set the repository Actions secret `DB_DSN` to a
PostgreSQL connection string before enabling the workflow; do not commit it.
The database must be reachable from GitHub-hosted runners and the database user
must be able to create and update the upper-air table.

Run the workflow manually from the Actions tab to import a different date
range; provide both start and end dates in `YYYY-MM-DD` format, or leave
both blank for the default range. The workflow runs only on `main`.

The importer logs and skips errors for individual soundings, including missing
archive data and database write errors. A successful workflow therefore does
not guarantee that every sounding was imported; check the logs for `Skipped`.

## Scheduled surface observations

The surface workflow runs daily at 06:30 UTC for the previous three completed
UTC days. It imports IEM METAR for HKNA, HKNW, HKNC and HKRE into
`kmd_metar_obs`, and uses the Wyoming surface fetcher for its station map
(including neighboring Tanzanian stations). Wyoming METAR reports go to
`kmd_metar_obs`; Wyoming SYNOP reports go to `kmd_synop_obs` as raw text only,
because their decoded fields have not been validated. They do not overwrite
existing reports. Manual Form 737 records in `kmd_meteogram_obs` are never
modified by these imports. IEM updates do not overwrite technologist-entered
METAR reports. The database user must be able to create and update these tables.

The workflow requires the same `DB_DSN` Actions secret. A manual run can
specify a single UTC date, or leave it blank for the default range. A job fails
on fetch or database errors, on an empty IEM import, or when Wyoming yields no
SYNOP reports for a day; the two sources run independently. Wyoming source
availability is not guaranteed, so inspect failed-run logs and rerun as needed.
