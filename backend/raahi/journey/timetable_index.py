"""Timetable loading, route indexing, and fast lookups for Person 2 (journey).

Loads the raw timetable CSV once (reusing ``reconstruct_train_route`` and
``resolve_route_stop_times``), preserves stop sequence and derived day offsets,
and indexes trains and station departures for fast lookup without re-parsing CSVs
on every API request.
"""

from __future__ import annotations

import csv
import json
from collections import defaultdict
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Mapping

from raahi.journey.station_index import DEFAULT_TIMETABLE_CSV
from raahi.journey.time_utils import resolve_route_stop_times
from raahi.journey.timetable_inspection import reconstruct_train_route


@dataclass(frozen=True)
class TimetableStop:
    """Single stop on a train's reconstructed timetable route."""

    stop_seq: int
    station_code: str
    station_name: str
    distance_km: float
    arrival_time: str
    departure_time: str
    arr_min_from_origin_day0: int | None
    dep_min_from_origin_day0: int | None
    arr_day_offset: int | None
    dep_day_offset: int | None

    @property
    def arr_min_of_day(self) -> int | None:
        if self.arr_min_from_origin_day0 is None:
            return None
        return self.arr_min_from_origin_day0 % 1440

    @property
    def dep_min_of_day(self) -> int | None:
        if self.dep_min_from_origin_day0 is None:
            return None
        return self.dep_min_from_origin_day0 % 1440


@dataclass(frozen=True)
class TrainSchedule:
    """Complete reconstructed schedule of a single train."""

    train_number: str
    train_name: str
    stops: tuple[TimetableStop, ...]
    is_placeholder: bool
    reconstruction_notes: tuple[str, ...] = ()

    @property
    def origin_code(self) -> str:
        return self.stops[0].station_code if self.stops else ""

    @property
    def terminus_code(self) -> str:
        return self.stops[-1].station_code if self.stops else ""

    def stop_index(self, station_code: str) -> int | None:
        code = station_code.strip().upper()
        for idx, stop in enumerate(self.stops):
            if stop.station_code == code:
                return idx
        return None

    def get_stop(self, station_code: str) -> TimetableStop | None:
        idx = self.stop_index(station_code)
        return self.stops[idx] if idx is not None else None

    def has_segment(self, origin_code: str, destination_code: str) -> bool:
        i = self.stop_index(origin_code)
        j = self.stop_index(destination_code)
        return i is not None and j is not None and i < j

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "train_number": self.train_number,
            "train_name": self.train_name,
            "origin": self.origin_code,
            "terminus": self.terminus_code,
            "stop_count": len(self.stops),
            "is_placeholder": self.is_placeholder,
        }


@dataclass(frozen=True)
class StationDeparture:
    """Indexed departure entry for a train departing a station."""

    train_number: str
    train_name: str
    station_code: str
    stop_seq: int
    dep_min_of_day: int
    dep_day_offset_in_train: int
    dep_min_from_origin_day0: int
    is_placeholder: bool


class TimetableIndex:
    """In-memory indexed timetable supporting train, station, and segment queries."""

    def __init__(self, trains: Iterable[TrainSchedule]) -> None:
        self._trains: dict[str, TrainSchedule] = {
            t.train_number: t for t in trains
        }
        self._departures_by_station: dict[str, list[StationDeparture]] = defaultdict(list)
        self._trains_by_station: dict[str, list[str]] = defaultdict(list)

        for train in sorted(self._trains.values(), key=lambda t: t.train_number):
            total_stops = len(train.stops)
            for idx, stop in enumerate(train.stops):
                self._trains_by_station[stop.station_code].append(train.train_number)
                # Exclude terminus stops since a train does not depart onward from terminus.
                if idx < total_stops - 1 and stop.dep_min_from_origin_day0 is not None:
                    self._departures_by_station[stop.station_code].append(
                        StationDeparture(
                            train_number=train.train_number,
                            train_name=train.train_name,
                            station_code=stop.station_code,
                            stop_seq=stop.stop_seq,
                            dep_min_of_day=stop.dep_min_from_origin_day0 % 1440,
                            dep_day_offset_in_train=stop.dep_day_offset or 0,
                            dep_min_from_origin_day0=stop.dep_min_from_origin_day0,
                            is_placeholder=train.is_placeholder,
                        )
                    )

        for station_code in self._departures_by_station:
            self._departures_by_station[station_code].sort(
                key=lambda d: (d.dep_min_of_day, d.train_number)
            )

    @property
    def train_count(self) -> int:
        return len(self._trains)

    @property
    def station_count(self) -> int:
        return len(self._trains_by_station)

    def get_train(self, train_number: str) -> TrainSchedule | None:
        if not train_number:
            return None
        return self._trains.get(train_number.strip())

    def all_trains(self) -> list[TrainSchedule]:
        return [self._trains[k] for k in sorted(self._trains)]

    def search_trains(self, query: str, limit: int = 20) -> list[TrainSchedule]:
        raw = query.strip()
        if not raw:
            return self.all_trains()[:limit]
        lower_q = raw.lower()
        scored: list[tuple[int, str, TrainSchedule]] = []
        for train in self._trains.values():
            num = train.train_number
            name_lower = train.train_name.lower()
            if num == raw:
                rank = 0
            elif num.startswith(raw):
                rank = 1
            elif name_lower.startswith(lower_q):
                rank = 2
            elif raw in num or lower_q in name_lower:
                rank = 3
            else:
                continue
            scored.append((rank, num, train))
        scored.sort(key=lambda item: (item[0], item[1]))
        return [item[2] for item in scored[:limit]]

    def trains_at_station(self, station_code: str) -> list[TrainSchedule]:
        code = station_code.strip().upper()
        return [
            self._trains[num]
            for num in self._trains_by_station.get(code, [])
            if num in self._trains
        ]

    def departures_from_station(
        self, station_code: str, *, include_placeholders: bool = False
    ) -> list[StationDeparture]:
        code = station_code.strip().upper()
        deps = self._departures_by_station.get(code, [])
        if include_placeholders:
            return list(deps)
        return [d for d in deps if not d.is_placeholder]

    def save_compiled_json(self, path: str | Path) -> Path:
        """Persist the indexed schedules as compact JSON for fast cold starts."""
        out_path = Path(path)
        payload = {
            "train_count": self.train_count,
            "trains": [
                {
                    "train_number": t.train_number,
                    "train_name": t.train_name,
                    "is_placeholder": t.is_placeholder,
                    "reconstruction_notes": list(t.reconstruction_notes),
                    "stops": [asdict(s) for s in t.stops],
                }
                for t in self.all_trains()
            ],
        }
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload), encoding="utf-8")
        return out_path

    @classmethod
    def from_compiled_json(cls, path: str | Path) -> "TimetableIndex":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        trains = [
            TrainSchedule(
                train_number=t["train_number"],
                train_name=t["train_name"],
                is_placeholder=bool(t["is_placeholder"]),
                reconstruction_notes=tuple(t.get("reconstruction_notes", ())),
                stops=tuple(TimetableStop(**s) for s in t["stops"]),
            )
            for t in data["trains"]
        ]
        return cls(trains)

    @classmethod
    def from_rows(cls, rows: Iterable[Mapping[str, str]]) -> "TimetableIndex":
        """Build a ``TimetableIndex`` from raw timetable CSV row mappings."""
        by_train: dict[str, list[dict[str, str]]] = defaultdict(list)
        for row in rows:
            train_no = (row.get("trainNumber") or "").strip()
            if train_no:
                by_train[train_no].append(dict(row))

        schedules: list[TrainSchedule] = []
        for train_no in sorted(by_train):
            trows = by_train[train_no]
            train_name = next(
                ((r.get("trainName") or "").strip() for r in trows if (r.get("trainName") or "").strip()),
                "",
            )
            reconstructed, notes = reconstruct_train_route(trows)
            dedup_dicts = [
                {
                    "station_code": s.station_code,
                    "station_name": s.station_name,
                    "distance": str(s.distance_km),
                    "arrivalTime": s.arrival_time,
                    "departureTime": s.departure_time,
                }
                for s in reconstructed
            ]
            notes_list = list(notes)
            try:
                resolved_times = resolve_route_stop_times(dedup_dicts)
                stops = tuple(
                    TimetableStop(
                        stop_seq=rec.stop_seq,
                        station_code=rec.station_code.strip().upper(),
                        station_name=rec.station_name.strip(),
                        distance_km=rec.distance_km,
                        arrival_time=rec.arrival_time,
                        departure_time=rec.departure_time,
                        arr_min_from_origin_day0=rt.arr_min_from_origin_day0,
                        dep_min_from_origin_day0=rt.dep_min_from_origin_day0,
                        arr_day_offset=rt.arr_day_offset,
                        dep_day_offset=rt.dep_day_offset,
                    )
                    for rec, rt in zip(reconstructed, resolved_times)
                )
            except ValueError as exc:
                notes_list.append(f"BROKEN_TIMETABLE: {exc}")
                stops = tuple(
                    TimetableStop(
                        stop_seq=rec.stop_seq,
                        station_code=rec.station_code.strip().upper(),
                        station_name=rec.station_name.strip(),
                        distance_km=rec.distance_km,
                        arrival_time=rec.arrival_time,
                        departure_time=rec.departure_time,
                        arr_min_from_origin_day0=None,
                        dep_min_from_origin_day0=None,
                        arr_day_offset=None,
                        dep_day_offset=None,
                    )
                    for rec in reconstructed
                )

            time_pairs = {
                (s.arrival_time.strip(), s.departure_time.strip())
                for s in reconstructed
            }
            is_placeholder = len(reconstructed) > 2 and len(time_pairs) == 1

            schedules.append(
                TrainSchedule(
                    train_number=train_no,
                    train_name=train_name,
                    stops=stops,
                    is_placeholder=is_placeholder,
                    reconstruction_notes=tuple(notes_list),
                )
            )

        return cls(schedules)

    @classmethod
    def from_csv(cls, csv_path: str | Path = DEFAULT_TIMETABLE_CSV) -> "TimetableIndex":
        path = Path(csv_path)
        if not path.exists():
            raise FileNotFoundError(f"Timetable CSV not found: {path}")
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            return cls.from_rows(csv.DictReader(handle))


@lru_cache(maxsize=4)
def get_timetable_index(
    csv_path: str | Path = DEFAULT_TIMETABLE_CSV,
) -> TimetableIndex:
    """Cached timetable index loader so requests never re-parse the CSV."""
    return TimetableIndex.from_csv(csv_path)
