"""Decode one land SYNOP report for technologist review."""

import re
import warnings
from dataclasses import dataclass
from datetime import date, datetime, timezone

from pymetdecoder import DecodeError, DecodeWarning
from pymetdecoder.synop import SYNOP

from metos.ingestion.stations import FORM_737_STATIONS


@dataclass(frozen=True)
class DecodedSynop:
    wmo_station_id: str
    icao_code: str
    observation_time_utc: str
    temperature_c: float | None
    dewpoint_c: float | None
    wind_direction_deg: float | None
    wind_speed_kt: float | None
    pressure_hpa: float | None
    sea_level_pressure_hpa: float | None
    cloud_amount: str | None
    present_weather: str | None
    raw_synop: str


class SynopDecoder:
    """Validate the report identity and decode supported FM-12 measurements."""

    def __init__(self, stations=FORM_737_STATIONS):
        self.stations = {f"63{station['wmo'].zfill(3)}": station["icao"] for station in stations}

    def decode(
        self, raw: str, selected_date: str, hour: int | None = None,
        wind_indicator: str | None = None,
    ) -> DecodedSynop:
        raw = (raw or "").strip().upper()
        if len(raw) > 5000:
            raise ValueError("SYNOP report is too long.")
        raw = raw.rstrip("=").strip()
        groups = raw.split()
        if groups and re.fullmatch(r"\d{5}", groups[0]):
            try:
                day = date.fromisoformat(selected_date)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Invalid SYNOP date: {exc}") from exc
            if isinstance(hour, bool) or not isinstance(hour, int) or not 0 <= hour <= 23:
                raise ValueError("Select the UTC hour for a SYNOP without an AAXX header.")
            if wind_indicator not in ("0", "1", "3", "4"):
                raise ValueError("Select the wind indicator for a SYNOP without an AAXX header.")
            groups = ["AAXX", f"{day.day:02d}{hour:02d}{wind_indicator}", *groups]
        if (len(groups) < 5 or groups[0] != "AAXX"
                or not re.fullmatch(r"\d{4}[0134]", groups[1])
                or not re.fullmatch(r"\d{5}", groups[2])
                or any(not re.fullmatch(r"[0-9/]{3,5}", group) for group in groups[3:])):
            raise ValueError("Paste one complete land SYNOP: AAXX YYGGiw IIiii followed by report groups.")
        station = groups[2]
        if station not in self.stations:
            raise ValueError(f"Station {station} is not in the dashboard station list.")
        try:
            day = date.fromisoformat(selected_date)
            if day.day != int(groups[1][:2]):
                raise ValueError("SYNOP day must match the selected UTC date.")
            observed = datetime(day.year, day.month, day.day, int(groups[1][2:4]), tzinfo=timezone.utc)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid SYNOP date or time: {exc}") from exc

        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", DecodeWarning)
                decoded = SYNOP().decode(" ".join(groups))
        except (DecodeError, DecodeWarning) as exc:
            raise ValueError(f"Cannot safely decode SYNOP: {exc}") from exc
        if decoded.get("_error"):
            raise ValueError("SYNOP contains invalid report groups.")
        exact = decoded.get("exact_obs_time")
        if exact:
            exact_hour = (exact.get("hour") or {}).get("value")
            minute = (exact.get("minute") or {}).get("value")
            if exact_hour != observed.hour or minute is None or not 0 <= minute <= 59:
                raise ValueError("SYNOP exact observation time does not match the report hour.")
            observed = observed.replace(minute=minute)

        def value(field):
            return (decoded.get(field) or {}).get("value")

        wind = decoded.get("surface_wind") or {}
        direction = (wind.get("direction") or {}).get("value")
        speed = wind.get("speed") or {}
        speed_kt = speed.get("value")
        if speed_kt is not None:
            if speed.get("unit") == "m/s":
                speed_kt *= 1.943844492
            elif speed.get("unit") != "KT":
                raise ValueError("SYNOP wind speed unit is unknown.")
        cloud = value("cloud_cover")
        weather = value("present_weather")
        return DecodedSynop(
            station, self.stations[station], observed.isoformat(),
            value("air_temperature"), value("dewpoint_temperature"), direction, speed_kt,
            value("station_pressure"), value("sea_level_pressure"),
            f"{cloud} oktas" if cloud is not None and 0 <= cloud <= 8 else None,
            str(weather) if weather is not None else None, " ".join(groups),
        )
