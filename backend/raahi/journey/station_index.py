"""Canonical station index built from timetable and zone mapping (Person 2).

Uses ``station_code`` as the canonical station identifier, normalizes station
names for lookup, preserves alternate spellings observed for the same
``station_code``, and explicitly flags ambiguous names shared by distinct
station codes without merging them.
"""

from __future__ import annotations

import csv
import json
import re
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Mapping

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_TIMETABLE_CSV = (
    REPO_ROOT
    / "data"
    / "raw"
    / "Indian-Railway-Network-and-Delays"
    / "train_routes_Sep2024.csv"
)
DEFAULT_ZONES_JSON = (
    REPO_ROOT
    / "data"
    / "raw"
    / "Indian-Railway-Network-and-Delays"
    / "stations_zones_mapping.json"
)

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


class StationNotFoundError(LookupError):
    """Raised when a station code or name cannot be resolved."""


class AmbiguousStationError(LookupError):
    """Raised when a station name matches multiple distinct station codes."""

    def __init__(self, query: str, candidates: list[StationRecord]) -> None:
        self.query = query
        self.candidates = candidates
        summary = ", ".join(f"{c.station_code} ({c.station_name})" for c in candidates)
        super().__init__(f"Ambiguous station name {query!r}; matches: {summary}")


@dataclass(frozen=True)
class StationRecord:
    """Canonical metadata for a single railway station code."""

    station_code: str
    station_name: str
    alternate_names: tuple[str, ...]
    zone: str | None
    train_count: int
    ambiguous_name: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def normalize_station_name(name: str) -> str:
    """Lowercase and collapse punctuation/whitespace for name matching."""
    cleaned = _NON_ALNUM_RE.sub(" ", name.strip().lower())
    return " ".join(cleaned.split())


class StationIndex:
    """In-memory canonical lookup index for stations."""

    def __init__(self, records: Iterable[StationRecord]) -> None:
        self._by_code: dict[str, StationRecord] = {}
        self._by_norm_name: dict[str, list[StationRecord]] = defaultdict(list)

        raw_records = list(records)
        # First pass: detect normalized names shared by >1 distinct station_code.
        name_to_codes: dict[str, set[str]] = defaultdict(set)
        for rec in raw_records:
            for nm in (rec.station_name, *rec.alternate_names):
                norm = normalize_station_name(nm)
                if norm:
                    name_to_codes[norm].add(rec.station_code)

        for rec in sorted(raw_records, key=lambda r: r.station_code):
            primary_norm = normalize_station_name(rec.station_name)
            is_ambiguous = bool(primary_norm and len(name_to_codes[primary_norm]) > 1)
            final_rec = StationRecord(
                station_code=rec.station_code,
                station_name=rec.station_name,
                alternate_names=rec.alternate_names,
                zone=rec.zone,
                train_count=rec.train_count,
                ambiguous_name=is_ambiguous,
            )
            self._by_code[final_rec.station_code] = final_rec
            seen_norms: set[str] = set()
            for nm in (final_rec.station_name, *final_rec.alternate_names):
                norm = normalize_station_name(nm)
                if norm and norm not in seen_norms:
                    seen_norms.add(norm)
                    self._by_norm_name[norm].append(final_rec)

    @property
    def count(self) -> int:
        return len(self._by_code)

    def all_stations(self) -> list[StationRecord]:
        return list(self._by_code.values())

    def lookup_by_code(self, code: str) -> StationRecord | None:
        if not code:
            return None
        return self._by_code.get(code.strip().upper())

    def lookup_candidates_by_name(self, name: str) -> list[StationRecord]:
        norm = normalize_station_name(name)
        if not norm:
            return []
        return list(self._by_norm_name.get(norm, []))

    def lookup_by_name(self, name: str) -> StationRecord:
        candidates = self.lookup_candidates_by_name(name)
        if not candidates:
            raise StationNotFoundError(f"Unknown station name: {name!r}")
        if len(candidates) > 1:
            raise AmbiguousStationError(name, candidates)
        return candidates[0]

    def resolve(self, query: str) -> StationRecord:
        """Resolve a station code or unambiguous station name."""
        text = query.strip()
        if not text:
            raise StationNotFoundError("Station query is empty")
        by_code = self.lookup_by_code(text)
        if by_code is not None:
            return by_code
        return self.lookup_by_name(text)

    def search(self, query: str, limit: int = 20) -> list[StationRecord]:
        """Search stations by code prefix, name prefix, or substring."""
        raw = query.strip()
        if not raw:
            return sorted(
                self._by_code.values(),
                key=lambda r: (-r.train_count, r.station_code),
            )[:limit]

        upper_q = raw.upper()
        norm_q = normalize_station_name(raw)

        scored: list[tuple[int, int, str, StationRecord]] = []
        for rec in self._by_code.values():
            code = rec.station_code
            names = [normalize_station_name(n) for n in (rec.station_name, *rec.alternate_names) if n]

            rank: int | None = None
            if code == upper_q:
                rank = 0
            elif any(n == norm_q for n in names if norm_q):
                rank = 1
            elif code.startswith(upper_q):
                rank = 2
            elif any(n.startswith(norm_q) for n in names if norm_q):
                rank = 3
            elif upper_q in code or (norm_q and any(norm_q in n for n in names)):
                rank = 4

            if rank is not None:
                scored.append((rank, -rec.train_count, code, rec))

        scored.sort(key=lambda item: (item[0], item[1], item[2]))
        return [item[3] for item in scored[:limit]]

    @classmethod
    def from_rows(
        cls,
        rows: Iterable[Mapping[str, str]],
        zones_mapping: Mapping[str, str] | None = None,
    ) -> "StationIndex":
        """Build a ``StationIndex`` from raw timetable row mappings."""
        name_counts: dict[str, Counter[str]] = defaultdict(Counter)
        trains_per_station: dict[str, set[str]] = defaultdict(set)
        all_codes: set[str] = set()

        for row in rows:
            code = (row.get("station_code") or "").strip().upper()
            if not code:
                continue
            all_codes.add(code)
            raw_name = (row.get("station_name") or "").strip()
            if raw_name:
                name_counts[code][raw_name] += 1
            train_no = (row.get("trainNumber") or "").strip()
            if train_no:
                trains_per_station[code].add(train_no)

        if zones_mapping:
            all_codes.update(k.strip().upper() for k in zones_mapping if k.strip())

        records: list[StationRecord] = []
        for code in sorted(all_codes):
            counts = name_counts.get(code)
            if counts:
                ordered_names = [
                    nm for nm, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
                ]
                primary_name = ordered_names[0]
                alt_names = tuple(ordered_names[1:])
            else:
                primary_name = ""
                alt_names = ()

            zone = zones_mapping.get(code) if zones_mapping else None
            records.append(
                StationRecord(
                    station_code=code,
                    station_name=primary_name,
                    alternate_names=alt_names,
                    zone=zone,
                    train_count=len(trains_per_station.get(code, ())),
                )
            )

        return cls(records)

    @classmethod
    def from_files(
        cls,
        csv_path: str | Path = DEFAULT_TIMETABLE_CSV,
        zones_path: str | Path | None = DEFAULT_ZONES_JSON,
    ) -> "StationIndex":
        """Load a ``StationIndex`` from timetable CSV and optional zone JSON."""
        cpath = Path(csv_path)
        if not cpath.exists():
            raise FileNotFoundError(f"Timetable CSV not found: {cpath}")

        zones_data: dict[str, str] | None = None
        if zones_path is not None:
            zpath = Path(zones_path)
            if zpath.exists():
                loaded = json.loads(zpath.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    zones_data = {
                        str(k).strip().upper(): str(v).strip()
                        for k, v in loaded.items()
                    }

        with cpath.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            return cls.from_rows(reader, zones_mapping=zones_data)


@lru_cache(maxsize=4)
def get_station_index(
    csv_path: str | Path = DEFAULT_TIMETABLE_CSV,
    zones_path: str | Path | None = DEFAULT_ZONES_JSON,
) -> StationIndex:
    """Cached loader so API requests do not re-parse the timetable CSV."""
    return StationIndex.from_files(csv_path=csv_path, zones_path=zones_path)
