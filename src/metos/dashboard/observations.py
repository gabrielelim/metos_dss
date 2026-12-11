"""Normalize stored observations for source-aware dashboard views."""

import pandas as pd

from metos.ingestion.stations import station_identifier, station_wmo_id


def prepare_observations(source, imported, manual, stations):
    imported = imported.copy()
    if source == "METAR":
        if not imported.empty:
            # Older IEM imports stored altimeter inches of mercury in this column.
            legacy = (
                imported["source"].eq("IEM ASOS/METAR")
                & imported["pressure_hpa"].between(20, 40)
            )
            imported.loc[legacy, "pressure_hpa"] *= 33.8638866667
        imported["display_source"] = "METAR"
        imported["pressure_kind"] = "QNH"
        imported["raw_report"] = imported.get("raw_metar")
        imported["sea_level_pressure_hpa"] = None
        frames = [imported]
    else:
        station_ids = {
            station_wmo_id(item): station_identifier(item)
            for item in stations
        }
        if not imported.empty:
            imported["icao_code"] = imported["icao_code"].where(
                imported["icao_code"].notna() & imported["icao_code"].ne(""),
                imported["wmo_station_id"].map(station_ids),
            )
        imported["display_source"] = "Imported SYNOP"
        if "source" in imported.columns:
            imported.loc[imported["source"].isin(["WIS2 BUFR", "WIS2 FM-12"]), "display_source"] = (
                "WIS2 SYNOP"
            )
            imported.loc[imported["source"] == "Technologist SYNOP", "display_source"] = (
                "Technologist SYNOP"
            )
            imported.loc[imported["source"] == "WIS2 pending", "display_source"] = (
                "WIS2 SYNOP · pending save"
            )
        imported["pressure_kind"] = "Station pressure"
        imported["raw_report"] = imported.get("raw_synop")
        manual = manual.rename(columns={
            "temp_dry_c": "temperature_c",
            "wind_dir_deg": "wind_direction_deg",
            "present_wx_code": "present_weather",
        }).copy()
        if not manual.empty:
            manual["observation_time_utc"] = (
                manual["obs_date"] + "T" + manual["obs_hour_utc"].str[:2] + ":"
                + manual["obs_hour_utc"].str[2:] + ":00+00:00"
            )
        if (
            not imported.empty
            and not manual.empty
            and "source" in imported.columns
            and "source" in manual.columns
        ):
            imported_wis2 = imported[
                imported["source"].isin(["WIS2 BUFR", "WIS2 FM-12", "WIS2 pending"])
            ]
            if not imported_wis2.empty:
                imported_keys = set(zip(
                    imported_wis2["icao_code"],
                    pd.to_datetime(imported_wis2["observation_time_utc"], utc=True),
                ))
                manual_keys = pd.Series(
                    list(zip(
                        manual["icao_code"],
                        pd.to_datetime(manual["observation_time_utc"], utc=True),
                    )),
                    index=manual.index,
                )
                duplicate_wis2 = (
                    manual["source"].isin(["WIS2 BUFR", "WIS2 FM-12"])
                    & manual_keys.isin(imported_keys)
                )
                manual = manual.loc[~duplicate_wis2].copy()
        manual["display_source"] = "Form 737"
        manual["pressure_kind"] = "QNH"
        if "source" in manual.columns:
            wis2_rows = manual["source"].isin(["WIS2 BUFR", "WIS2 FM-12"])
            manual.loc[wis2_rows, "display_source"] = "WIS2 SYNOP"
            manual.loc[wis2_rows, "pressure_kind"] = "Station pressure"
        manual["sea_level_pressure_hpa"] = None
        manual["raw_report"] = None
        if not manual.empty:
            manual["cloud_amount"] = manual["cloud_oktas"].map(
                lambda value: f"{int(value)} oktas" if pd.notna(value) else None
            )
        frames = [imported, manual]

    columns = [
        "icao_code", "observation_time_utc", "temperature_c", "dewpoint_c",
        "wind_direction_deg", "wind_speed_kt", "pressure_hpa", "sea_level_pressure_hpa",
        "present_weather", "cloud_amount", "visibility_km", "display_source",
        "pressure_kind", "raw_report",
    ]
    frames = [frame.reindex(columns=columns) for frame in frames if not frame.empty]
    if not frames:
        return pd.DataFrame(columns=columns)
    result = pd.concat(frames, ignore_index=True)
    result["observation_time_utc"] = pd.to_datetime(result["observation_time_utc"], utc=True)
    return result.sort_values(["observation_time_utc", "display_source"], kind="stable")
