# metos_dss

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
`kmd_metar_obs`, and uses the existing Wyoming surface fetcher for its station
map (including neighboring Tanzanian stations). Wyoming SYNOP and METAR
observations share `kmd_meteogram_obs`; they are not saved to `kmd_synop_obs`.
The database user must be able to create and update these tables.

The workflow requires the same `DB_DSN` Actions secret. A manual run can
specify a single UTC date, or leave it blank for the default range. A job fails
on fetch or database errors, on an empty IEM import, or when Wyoming yields no
SYNOP reports for a day; the two sources run independently. Wyoming source
availability is not guaranteed, so inspect failed-run logs and rerun as needed.
