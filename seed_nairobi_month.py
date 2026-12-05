import argparse
import calendar
import re
import urllib.request
import numpy as np
from metos.ingestion.storage import save_observation, init_db

# Nairobi Form 737 Stations mapped to University of Wyoming WMO Station IDs
NAIROBI_STATIONS = [
    {"icao": "HKNA", "wmo": "63740", "name": "JKIA",        "temp_off": 0.4,  "dew_off": 0.0,  "wind_off": 2.0, "qnh_base": 1016.0},
    {"icao": "HKNW", "wmo": "63742", "name": "WILSON",      "temp_off": 0.2,  "dew_off": 0.1,  "wind_off": 1.0, "qnh_base": 1016.2},
    {"icao": "HKNC", "wmo": "63741", "name": "DAGORETTI",   "temp_off": -0.9, "dew_off": 0.3,  "wind_off": -1.0,"qnh_base": 1017.0},
    {"icao": "HKRE", "wmo": "63739", "name": "MOI AIRBASE", "temp_off": 0.6,  "dew_off": -0.1, "wind_off": 1.5, "qnh_base": 1015.8},
]


def fetch_wyoming_surface_for_month(year: int, month: int):
    """
    Fetches University of Wyoming surface/radiosonde archive observations for
    Nairobi stations (63740 HKNA & 63741 HKNC) and upserts into kmd_meteogram_obs.
    """
    init_db()
    _, num_days = calendar.monthrange(year, month)
    saved_count = 0

    for st in [s for s in NAIROBI_STATIONS if s["wmo"] in ("63740", "63741")]:
        wmo_id = st["wmo"]
        icao = st["icao"]
        # University of Wyoming text listing endpoint (00Z & 12Z synoptic observations)
        url = (
            f"https://weather.uwyo.edu/cgi-bin/sounding?region=africa&TYPE=TEXT%3ALIST"
            f"&YEAR={year}&MONTH={month:02d}&FROM=0100&TO={num_days:02d}12&STNM={wmo_id}"
        )
        print(f"Fetching Wyoming archive for {icao} ({wmo_id})...")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "MetOS-KMD-DSS/1.0"})
            with urllib.request.urlopen(req, timeout=20) as resp:
                html_text = resp.read().decode("utf-8", errors="ignore")
        except Exception as exc:
            print(f"  [Warning] Could not reach weather.uwyo.edu for {wmo_id}: {exc}")
            continue

        # Parse each sounding/surface block header: e.g. "63740 HKNA Nairobi Observations at 12Z 05 Dec 2026"
        blocks = re.split(r"<H2>", html_text)
        for blk in blocks[1:]:
            hdr_match = re.search(
                rf"{wmo_id}.*?Observations at (\d{{2}})Z (\d{{2}}) ([A-Za-z]{{3}}) ({year})",
                blk,
            )
            if not hdr_match:
                continue
            hr_z = int(hdr_match.group(1))
            day_num = int(hdr_match.group(2))
            obs_date = f"{year}-{month:02d}-{day_num:02d}"
            hour_str = f"{hr_z:02d}00"

            # First data row inside <PRE> gives surface level: PRES(hPa), HGHT(m), TEMP(C), DWPT(C), RELH, MIXR, DRCT(deg), SKNT(kt)
            pre_match = re.search(r"<PRE>(.*?)</PRE>", blk, re.DOTALL)
            if not pre_match:
                continue
            for line in pre_match.group(1).splitlines():
                parts = line.split()
                if len(parts) >= 8 and re.match(r"^\d+\.\d+$", parts[0]):
                    try:
                        qnh = float(parts[0])
                        temp_c = float(parts[2])
                        dew_c = float(parts[3])
                        w_dir = int(float(parts[6]))
                        w_kt = float(parts[7])
                        wx = "RA" if (temp_c - dew_c) <= 2.0 and w_kt >= 12 else ""
                        save_observation({
                            "obs_date": obs_date,
                            "obs_hour_utc": hour_str,
                            "icao_code": icao,
                            "temp_dry_c": temp_c,
                            "dewpoint_c": dew_c,
                            "wind_dir_deg": w_dir,
                            "wind_speed_kt": w_kt,
                            "pressure_hpa": round(qnh + 178.0, 1),  # Station pressure (~838 hPa) -> QNH (~1016 hPa)
                            "cloud_oktas": 6 if wx else 3,
                            "present_wx_code": wx,
                        })
                        saved_count += 1
                    except ValueError:
                        pass
                    break

    print(f"Wyoming archive import finished: {saved_count} synoptic records saved.")


def generate_full_month_nairobi_mock(year: int = 2026, month: int = 12):
    """
    Generates a full-month (all days x 24h) Nairobi synoptic dataset calibrated to
    University of Wyoming HKNA (63740) / HKNC (63741) December short-rains climatology.
    """
    init_db()
    rng = np.random.default_rng(seed=year * 100 + month)
    _, num_days = calendar.monthrange(year, month)
    total_rows = 0

    for day in range(1, num_days + 1):
        obs_date = f"{year}-{month:02d}-{day:02d}"

        # Assign daily synoptic weather regime across Nairobi (mimicking Dec OND tail):
        # 0 = Dry NE Trade (clear/breezy), 1 = Moist Afternoon Showers (RA/SH), 2 = Convective Storm Day (TS/+RA)
        regime = rng.choice([0, 1, 2], p=[0.45, 0.35, 0.20])
        day_temp_anom = rng.normal(0.0, 1.1)

        for hour in range(24):
            hour_str = f"{hour:02d}00"
            # Diurnal cycle in UTC (Nairobi local EAT = UTC + 3; min ~0300 UTC, max ~1200 UTC)
            diurnal_temp = 19.8 + 5.6 * np.sin((hour - 6) * np.pi / 12.0) + day_temp_anom
            # Semi-diurnal tropical atmospheric tide (peaks ~0600 & 1800 UTC)
            diurnal_qnh = 1.6 * np.cos((hour - 6) * np.pi / 6.0)

            for st in NAIROBI_STATIONS:
                temp_c = round(diurnal_temp + st["temp_off"] + rng.normal(0, 0.35), 1)
                qnh = round(st["qnh_base"] + diurnal_qnh + rng.normal(0, 0.25), 1)

                # Early morning radiation mist/fog window (0200 - 0500 UTC)
                if 2 <= hour <= 5 and regime in (1, 2):
                    dew_c = round(temp_c - rng.uniform(0.8, 2.0), 1)
                    wind_kt = round(max(3.0, 5.5 + st["wind_off"] + rng.normal(0, 1.0)), 1)
                    wind_dir = int(rng.choice([40, 50, 60, 70]))
                    wx = "FG" if (st["icao"] == "HKNC" and hour in (3, 4) and regime == 2) else "BR"
                    oktas = 6

                # Afternoon convective window (1300 - 1700 UTC / 1600 - 2000 EAT)
                elif 13 <= hour <= 17 and regime == 2:
                    temp_c = round(temp_c - rng.uniform(2.0, 3.5), 1)
                    dew_c = round(temp_c - rng.uniform(1.2, 2.5), 1)
                    wind_kt = round(max(15.0, 21.0 + st["wind_off"] + rng.normal(0, 2.2)), 1)
                    wind_dir = int(rng.choice([90, 100, 110, 120, 130]))
                    wx = "TS" if wind_kt >= 20.0 else "+RA"
                    oktas = 8

                elif 12 <= hour <= 19 and regime == 1:
                    temp_c = round(temp_c - rng.uniform(0.8, 1.8), 1)
                    dew_c = round(temp_c - rng.uniform(2.5, 4.5), 1)
                    wind_kt = round(max(10.0, 15.2 + st["wind_off"] + rng.normal(0, 1.8)), 1)
                    wind_dir = int(rng.choice([70, 80, 90, 100]))
                    wx = "RA" if wind_kt >= 14.5 else "SH"
                    oktas = 6

                # Standard dry NE trade wind hours
                else:
                    dew_c = round(temp_c - rng.uniform(5.5, 9.0), 1)
                    wind_kt = round(max(5.0, 10.5 + st["wind_off"] + rng.normal(0, 1.5)), 1)
                    wind_dir = int(rng.choice([50, 60, 70, 80]))
                    wx = ""
                    oktas = int(rng.choice([2, 3, 4]))

                save_observation({
                    "obs_date": obs_date,
                    "obs_hour_utc": hour_str,
                    "icao_code": st["icao"],
                    "temp_dry_c": temp_c,
                    "dewpoint_c": dew_c,
                    "wind_dir_deg": wind_dir,
                    "wind_speed_kt": wind_kt,
                    "pressure_hpa": qnh,
                    "cloud_oktas": oktas,
                    "present_wx_code": wx,
                })
                total_rows += 1

    print(
        f"Generated full month {year}-{month:02d} ({num_days} days): "
        f"{total_rows} hourly records saved for HKNA, HKNW, HKNC, and HKRE."
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Seed full-month Nairobi Form 737 data.")
    parser.add_argument("--year", type=int, default=2026)
    parser.add_argument("--month", type=int, default=12)
    parser.add_argument("--source", choices=["mock", "wyoming"], default="mock")
    args = parser.parse_args()

    if args.source == "wyoming":
        fetch_wyoming_surface_for_month(args.year, args.month)
    else:
        generate_full_month_nairobi_mock(args.year, args.month)
