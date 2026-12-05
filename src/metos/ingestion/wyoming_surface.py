import re
import time
import urllib.request
from datetime import datetime
from metos.ingestion.storage import save_observation, parse_raw_metar, init_db

FORM_737_STATION_MAP = {
    "HKME": "63695", "HKNY": "63694", "HKNI": "63717", "HKEM": "63720",
    "HKRE": "63739", "HKNA": "63740", "HKNW": "63742", "HKNC": "63741",
    "HKMA": "63624", "HKMY": "63619", "HKMB": "63641", "HKWJ": "63671",
    "HKGA": "63723", "HKMK": "63745", "HKMU": "63766", "HKVO": "63793",
    "HKLU": "63772", "HKML": "63799", "HKMS": "63798", "HKMP": "63797",
    "HKMO": "63820", "HTAR": "63789", "HTKJ": "63791", "HTMS": "63790",
    "HTSE": "63816",
}


def decode_fm12_synop_line(raw_line: str, obs_date: str, icao: str) -> dict | None:
    tokens = raw_line.strip().split()
    if len(tokens) < 4:
        return None

    time_grp = next((t for t in tokens if re.match(r"^\d{5}$", t)), None)
    hour_utc = f"{int(time_grp[2:4]):02d}00" if time_grp else "1200"

    temp_c, dew_c, wind_dir, wind_kt, qnh_hpa, oktas, wx_code = None, None, None, 0.0, None, None, ""

    st_wmo = FORM_737_STATION_MAP.get(icao, "")
    if st_wmo in tokens:
        idx = tokens.index(st_wmo)
        if idx + 2 < len(tokens) and re.match(r"^[0-9/]{5}$", tokens[idx + 2]):
            nddff = tokens[idx + 2]
            if nddff[0].isdigit():
                oktas = int(nddff[0])
            if nddff[1:3].isdigit():
                wind_dir = int(nddff[1:3]) * 10
            if nddff[3:5].isdigit():
                wind_kt = float(nddff[3:5])

    for grp in tokens:
        if not re.match(r"^\d{5}$", grp):
            continue
        if grp.startswith("1") and grp[1] in ("0", "1"):
            sign = -1.0 if grp[1] == "1" else 1.0
            temp_c = sign * (int(grp[2:5]) / 10.0)
        elif grp.startswith("2") and grp[1] in ("0", "1"):
            sign = -1.0 if grp[1] == "1" else 1.0
            dew_c = sign * (int(grp[2:5]) / 10.0)
        elif grp.startswith("4"):
            val = int(grp[1:5]) / 10.0
            qnh_hpa = val + 1000.0 if val < 500.0 else val
        elif grp.startswith("7"):
            ww = int(grp[1:3])
            if ww >= 95:
                wx_code = "TS"
            elif 60 <= ww <= 69:
                wx_code = "+RA" if ww in (63, 65) else "RA"
            elif 80 <= ww <= 82:
                wx_code = "SH"
            elif 40 <= ww <= 49:
                wx_code = "FG"
            elif ww == 10:
                wx_code = "BR"

    if temp_c is None and dew_c is None and wind_kt == 0.0:
        return None

    return {
        "obs_date": obs_date,
        "obs_hour_utc": hour_utc,
        "icao_code": icao,
        "temp_dry_c": temp_c,
        "dewpoint_c": dew_c,
        "wind_dir_deg": wind_dir,
        "wind_speed_kt": wind_kt,
        "pressure_hpa": qnh_hpa,
        "cloud_oktas": oktas,
        "present_wx_code": wx_code,
    }


def fetch_wyoming_surface_day(
    obs_date: str, stations: list[str] | None = None, *, strict: bool = False
) -> int:
    init_db()
    dt = datetime.strptime(obs_date, "%Y-%m-%d")
    date_compact = dt.strftime("%Y%m%d")
    target_icaos = stations or list(FORM_737_STATION_MAP.keys())
    saved = 0
    synop_saved = 0

    for icao in target_icaos:
        wmo_id = FORM_737_STATION_MAP.get(icao)

        if wmo_id:
            synop_url = (
                f"https://weather.uwyo.edu/cgi-bin/wyowx.fcgi?"
                f"TYPE=synop&DATE={date_compact}&HOUR=23&UNITS=M&STATION={wmo_id}"
            )
            try:
                req = urllib.request.Request(synop_url, headers={"User-Agent": "MetOS-KMD/1.0"})
                with urllib.request.urlopen(req, timeout=15) as resp:
                    text = resp.read().decode("utf-8", errors="ignore")
                clean_text = re.sub(r"<[^>]+>", " ", text)
                for report in clean_text.split("="):
                    if wmo_id in report:
                        rec = decode_fm12_synop_line(report, obs_date, icao)
                        if rec:
                            save_observation(rec)
                            saved += 1
                            synop_saved += 1
            except Exception as exc:
                if strict:
                    raise RuntimeError(f"SYNOP fetch/import failed for {icao} ({wmo_id})") from exc
                print(f"[SYNOP] {icao} ({wmo_id}) skipped: {exc}")

        metar_url = (
            f"https://weather.uwyo.edu/cgi-bin/wyowx.fcgi?"
            f"TYPE=metar&DATE={date_compact}&HOUR=23&UNITS=M&STATION={icao}"
        )
        try:
            req = urllib.request.Request(metar_url, headers={"User-Agent": "MetOS-KMD/1.0"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                text = resp.read().decode("utf-8", errors="ignore")
            clean_text = re.sub(r"<[^>]+>", "\n", text)
            for line in clean_text.splitlines():
                line_s = line.strip()
                if re.match(rf"^(?:METAR\s+|SPECI\s+)?{icao}\s+\d{{6}}Z\b", line_s):
                    rec = parse_raw_metar(line_s, obs_date)
                    save_observation(rec)
                    saved += 1
        except Exception as exc:
            if strict:
                raise RuntimeError(f"METAR fetch/import failed for {icao}") from exc
            print(f"[METAR] {icao} skipped: {exc}")

        time.sleep(0.2)

    print(f"Wyoming surface import for {obs_date}: {synop_saved} SYNOP and "
          f"{saved - synop_saved} METAR reports saved.")
    if strict and not synop_saved:
        raise RuntimeError(f"No Wyoming SYNOP reports saved for {obs_date}.")
    return saved
