"""End-to-end HTTP integration test over real timetable data (Person 2)."""

from __future__ import annotations

import json
import sys
import threading
import unittest
from pathlib import Path
from urllib.request import Request, urlopen

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from raahi.api.server import create_server  # noqa: E402
from raahi.api.service import RaahiApiService  # noqa: E402
from raahi.journey.station_index import DEFAULT_TIMETABLE_CSV  # noqa: E402


def _http_json(url: str, method: str = "GET", payload: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = Request(url, data=data, headers=headers, method=method)
    with urlopen(req, timeout=10) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


class EndToEndCorridorHttpTests(unittest.TestCase):
    def test_live_http_corridor_loop_against_real_timetable(self) -> None:
        if not DEFAULT_TIMETABLE_CSV.exists():
            self.skipTest("Raw dataset not present locally")

        svc = RaahiApiService(compiled_dir=None)
        server = create_server(host="127.0.0.1", port=0, service=svc)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"

        try:
            status, health = _http_json(f"{base}/api/health")
            self.assertEqual(status, 200)
            self.assertTrue(health["timetable"]["available"])
            self.assertEqual(health["timetable"]["train_count"], 3892)
            self.assertEqual(health["timetable"]["station_count"], 4735)

            status, st_res = _http_json(f"{base}/api/stations?q=Bareilly")
            self.assertEqual(status, 200)
            self.assertIn("BE", [s["station_code"] for s in st_res["stations"]])

            status, created = _http_json(
                f"{base}/api/trips",
                method="POST",
                payload={
                    "train_a": "13009",
                    "origin_station": "HWH",
                    "transfer_station": "BE",
                    "train_b": "14205",
                    "destination_station": "DLI",
                    "travel_date": "2026-12-18",
                    "transfer_type": "different_platform",
                },
            )
            self.assertEqual(status, 201)
            trip_id = created["trip_id"]
            self.assertEqual(
                created["itinerary"]["transfer"]["transfer_duration_min"], 78
            )
            self.assertEqual(created["risk_status"], "unavailable")
            self.assertIsNone(created["risk_assessment"])
            self.assertNotIn(
                "14205", [s["train_number"] for s in created["next_services"]]
            )

            # Normal tick (+10 min at LKO)
            status, sim_norm = _http_json(
                f"{base}/api/trips/{trip_id}/simulate",
                method="POST",
                payload={
                    "mode": "normal",
                    "last_station": "LKO",
                    "drift_min": 10,
                    "now": "2026-12-19T18:00:00+05:30",
                },
            )
            self.assertEqual(status, 200)
            self.assertEqual(sim_norm["simulation"]["status_event"]["delay_min"], 10)

            # Sudden jump (+90 min -> total 100 min -> arrives BE 23:58, missing 14205 at 23:36)
            status, sim_jump = _http_json(
                f"{base}/api/trips/{trip_id}/simulate",
                method="POST",
                payload={
                    "mode": "jump",
                    "injected_delay_min": 90,
                    "now": "2026-12-19T18:30:00+05:30",
                },
            )
            self.assertEqual(status, 200)
            self.assertEqual(sim_jump["simulation"]["status_event"]["delay_min"], 100)
            self.assertEqual(
                sim_jump["simulation"]["disruption_event"]["detail_type"],
                "DisruptionInjected",
            )
            next_trains = [s["train_number"] for s in sim_jump["trip"]["next_services"]]
            self.assertNotIn("14205", next_trains)

            # Blackout 40 min later -> data_age_min grows to 40.0
            status, sim_blackout = _http_json(
                f"{base}/api/trips/{trip_id}/simulate",
                method="POST",
                payload={
                    "mode": "blackout",
                    "now": "2026-12-19T19:10:00+05:30",
                },
            )
            self.assertEqual(status, 200)
            self.assertFalse(sim_blackout["simulation"]["emitted"])
            self.assertEqual(sim_blackout["trip"]["data_age_min"], 40.0)

            status, fetched = _http_json(f"{base}/api/trips/{trip_id}")
            self.assertEqual(status, 200)
            self.assertEqual(
                fetched["evaluated_at"], sim_blackout["trip"]["evaluated_at"]
            )
            self.assertEqual(fetched["data_age_min"], 40.0)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
