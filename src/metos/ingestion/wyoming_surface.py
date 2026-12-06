"""Import Wyoming surface reports without modifying Form 737 entries."""

import re
import time
import urllib.request
from datetime import datetime, timezone

from metos.ingestion.storage import (
    SYNOP_TABLE_SQL,
    get_connection,
    parse_raw_metar,
    save_metar_observations,
)

FORM_737_STATION_MAP = {
    "HKME": "63695", "HKNY": "63694", "HKNI": "63717", "HKEM": "63720",
    "HKRE": "63739", "HKNA": "63740", "HKNW": "63742", "HKNC": "63741",
    "HKMA": "63624", "HKMY": "63619", "HKMB": "63641", "HKWJ": "63671",
    "HKGA": "63723", "HKMK": "63745", "HKMU": "63766", "HKVO": "63793",
    "HKLU": "63772", "HKML": "63799", "HKMS": "63798", "HKMP": "63797",
    "HKMO": "63820", "HTAR": "63789", "HTKJ": "63791", "HTMS": "63790",
    "HTSE": "63816",
}


def _observation_time(obs_date, day, hour, minute):
    observed = datetime.strptime(obs_date, "%Y-%m-%d").replace(
        hour=int(hour), minute=int(minute), tzinfo=timezone.utc,
    )
    if observed.day != int(day):
        raise ValueError(f"Report day {day} does not match requested date {obs_date}")
    return observed.isoformat()


def _save_raw_synop(station, icao, observed, report):
    conn, dialect = get_connection()
    ph = "%s" if dialect == "postgres" else "?"
    try:
        with conn:
            cursor = conn.cursor()
            cursor.execute(SYNOP_TABLE_SQL)
            cursor.execute(
                f"""
                INSERT INTO kmd_synop_obs (
                    wmo_station_id, icao_code, observation_time_utc, raw_synop, source
                ) VALUES ({','.join([ph] * 5)})
                ON CONFLICT (wmo_station_id, observation_time_utc) DO NOTHING
                """,
                (station, icao, observed, report.strip(), "Wyoming SYNOP (raw)"),
            )
            return cursor.rowcount
    finally:
        conn.close()


def fetch_wyoming_surface_day(
    obs_date: str, stations: list[str] | None = None, *, strict: bool = False
) -> int:
    dt = datetime.strptime(obs_date, "%Y-%m-%d")
    date_compact = dt.strftime("%Y%m%d")
    target_icaos = stations or list(FORM_737_STATION_MAP)
    saved = 0
    synop_reports = 0

    for icao in target_icaos:
        wmo_id = FORM_737_STATION_MAP.get(icao)
        if wmo_id:
            synop_url = (
                "https://weather.uwyo.edu/cgi-bin/wyowx.fcgi?"
                f"TYPE=synop&DATE={date_compact}&HOUR=23&UNITS=M&STATION={wmo_id}"
            )
            try:
                req = urllib.request.Request(synop_url, headers={"User-Agent": "MetOS-KMD/1.0"})
                with urllib.request.urlopen(req, timeout=15) as resp:
                    text = resp.read().decode("utf-8", errors="strict")
                clean_text = re.sub(r"<[^>]+>", " ", text)
                header_time = None
                for report in clean_text.split("="):
                    tokens = report.split()
                    header = re.search(r"\bAAXX\s+(\S+)", report)
                    if header:
                        header_time = (
                            header.group(1)
                            if re.fullmatch(r"\d{4}[0134/]", header.group(1))
                            else None
                        )
                    if wmo_id not in tokens:
                        continue
                    index = tokens.index(wmo_id)
                    candidate = tokens[index - 1] if index else ""
                    group = (
                        candidate if re.fullmatch(r"\d{4}[0134/]", candidate)
                        else header_time
                    )
                    if group is None:
                        raise ValueError(f"No valid SYNOP observation time for {icao}")
                    observed = _observation_time(obs_date, group[:2], group[2:4], 0)
                    saved += _save_raw_synop(wmo_id, icao, observed, report)
                    synop_reports += 1
            except Exception as exc:
                if strict:
                    raise RuntimeError(f"SYNOP fetch/import failed for {icao} ({wmo_id})") from exc
                print(f"[SYNOP] {icao} ({wmo_id}) skipped: {exc}")

        metar_url = (
            "https://weather.uwyo.edu/cgi-bin/wyowx.fcgi?"
            f"TYPE=metar&DATE={date_compact}&HOUR=23&UNITS=M&STATION={icao}"
        )
        try:
            req = urllib.request.Request(metar_url, headers={"User-Agent": "MetOS-KMD/1.0"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                text = resp.read().decode("utf-8", errors="strict")
            clean_text = re.sub(r"<[^>]+>", "\n", text)
            for line in clean_text.splitlines():
                raw = line.strip()
                match = re.match(rf"^(?:METAR\s+|SPECI\s+)?{icao}\s+(\d{{2}})(\d{{2}})(\d{{2}})Z\b", raw)
                if not match:
                    continue
                observed = _observation_time(obs_date, *match.groups())
                parsed = parse_raw_metar(re.sub(r"^SPECI\s+", "", raw), obs_date)
                cloud = parsed["cloud_oktas"]
                record = (
                    icao, observed, raw, parsed["temp_dry_c"], parsed["dewpoint_c"],
                    parsed["wind_dir_deg"], parsed["wind_speed_kt"], parsed["pressure_hpa"],
                    f"{cloud} oktas" if cloud is not None else None,
                    parsed["present_wx_code"], "Wyoming METAR",
                )
                saved += save_metar_observations([record], overwrite=False)
        except Exception as exc:
            if strict:
                raise RuntimeError(f"METAR fetch/import failed for {icao}") from exc
            print(f"[METAR] {icao} skipped: {exc}")
        time.sleep(0.2)

    print(f"Wyoming surface import for {obs_date}: {synop_reports} SYNOP reports received, "
          f"{saved} new reports saved (SYNOP is stored as raw text only).")
    if strict and not synop_reports:
        raise RuntimeError(f"No Wyoming SYNOP reports received for {obs_date}.")
    return saved
