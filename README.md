# metos_dss

## Dashboard observations

Select a UTC date, region, station, and observation source (METAR or SYNOP).
Meteograms and Aviation show the selected source's temperature, dewpoint, wind
and pressure at each report's actual UTC time. Imported SYNOP and manual Form
737 observations remain separately identified in the SYNOP view; imported
station pressure and sea-level pressure are not labelled as QNH. The
Forecasters Desk uses the same source selector for its station matrix. Hydromet
rainfall remains an illustrative weather-code proxy, not measured precipitation;
Climate Analysis remains illustrative. Observation views refresh every minute
while the page is open.

Technologists sign in and use the separate Technologist Entry page. Manual Form
737 observations appear under SYNOP; newly pasted METAR reports appear under
METAR. Historical pasted METARs saved by older versions cannot be distinguished
from Form 737 entries. The app's `DB_DSN` must point to the same PostgreSQL
database as the importers. A missing import table or no reports for the selected
date is shown as no data; the SYNOP importer must run before imported SYNOP data
can appear.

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
