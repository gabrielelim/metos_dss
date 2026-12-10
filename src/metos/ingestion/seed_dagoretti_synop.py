"""Seed the user-supplied Dagoretti Corner SYNOP reports into the database."""

from metos.ingestion.storage import SynopRepository
from metos.ingestion.synop_decoder import SynopDecoder

REPORTS = (
    (
        "2026-12-10",
        "AAXX 10074 63741 42580 50105 10204 20156 38253 48546 85201 333 58003 85821==",
    ),
    (
        "2026-12-10",
        "AAXX 10064 63741 22580 60308 10196 20147 38250 48543 86200 333 20170 58000 60005 86821==",
    ),
    (
        "2026-12-10",
        "AAXX 10054 63741 42480 70305 10177 20151 38247 48542 875// 333 59001 87619==",
    ),
    (
        "2026-12-09",
        "AAXX 09184 63741 22580 30706 10194 20146 38238 48531 83530 333 10265 59007 60005 84621==",
    ),
    (
        "2026-12-09",
        "AAXX 09174 63741 42580 49906 10200 20146 38231 48523 84530 333 59010 84621==",
    ),
    (
        "2026-12-09",
        "AAXX 09154 63741 42580 40614 10228 20133 38216 48504 84431 333 59008 84624==",
    ),
    (
        "2026-12-09",
        "AAXX 09144 63741 42580 30710 10248 20127 38211 48497 83201 333 59008 83826==",
    ),
    (
        "2026-12-09",
        "AAXX 09124 63741 22580 20404 10264 20115 38212 48497 82201 333 59010 60005 82827==",
    ),
    (
        "2026-12-09",
        "AAXX 09114 63741 42580 30607 10255 20128 38224 48509 83201 333 59005 83827==",
    ),
    (
        "2026-12-09",
        "AAXX 09104 63741 42580 30710 10251 20133 38232 48520 83201 333 59011 83826==",
    ),
    (
        "2026-12-09",
        "AAXX 09094 63741 42580 30805 10244 20139 38239 48527 83201 333 59008 83825==",
    ),
    (
        "2026-12-09",
        "AAXX 09084 63741 42580 40603 10227 20130 38246 48536 84200 333 59007 84824==",
    ),
    (
        "2026-12-09",
        "AAXX 09074 63741 42580 23503 10223 20146 38250 48541 82200 333 59006 82823==",
    ),
)


def seed_dagoretti_synop(repository=None):
    decoder = SynopDecoder()
    decoded = [decoder.decode(raw, day) for day, raw in REPORTS]
    repo = repository or SynopRepository()
    inserted = sum(repo.save(report, source="User-supplied SYNOP") for report in decoded)
    return inserted, len(decoded) - inserted


if __name__ == "__main__":
    inserted, existing = seed_dagoretti_synop()
    print(f"Inserted {inserted} Dagoretti Corner SYNOP reports; {existing} already existed.")
