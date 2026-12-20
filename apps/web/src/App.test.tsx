import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { vi } from "vitest";
import App from "./App";
import type { HealthResponse, SimulateResponse, TripResponse } from "./types";

const HEALTH_OK: HealthResponse = {
  status: "ok",
  service: "raahi-person2-api",
  time: "2026-12-18T10:00:00+05:30",
  timetable: {
    available: true,
    source: "train_routes_Sep2024.csv",
    train_count: 3892,
    station_count: 4735,
  },
  intelligence: {
    compiled_distributions_available: false,
    compiled_dir: null,
  },
  active_trips: 0,
};

const SAMPLE_TRIP: TripResponse = {
  trip_id: "trip-demo1",
  created_at: "2026-12-18T10:01:00+05:30",
  email: null,
  evaluated_at: "2026-12-19T22:00:00+05:30",
  itinerary: {
    travel_date: "2026-12-18",
    leg_a: {
      train_number: "13009",
      train_name: "Doon Express",
      series_key: "13009#2026-12-18",
      origin_station: "HWH",
      origin_name: "Howrah",
      destination_station: "BE",
      destination_name: "Bareilly",
      origin_travel_date: "2026-12-18",
      scheduled_departure: "2026-12-18T20:25:00+05:30",
      scheduled_arrival: "2026-12-19T22:18:00+05:30",
      duration_min: 1553,
      origin_stop_seq: 1,
      destination_stop_seq: 57,
      distance_km: 1215,
    },
    leg_b: {
      train_number: "14205",
      train_name: "Ayodhya Express",
      series_key: "14205#2026-12-19",
      origin_station: "BE",
      origin_name: "Bareilly",
      destination_station: "DLI",
      destination_name: "Delhi",
      origin_travel_date: "2026-12-19",
      scheduled_departure: "2026-12-19T23:36:00+05:30",
      scheduled_arrival: "2026-12-20T04:20:00+05:30",
      duration_min: 284,
      origin_stop_seq: 6,
      destination_stop_seq: 11,
      distance_km: 244,
    },
    transfer: {
      transfer_id: "xfer-trip-demo1",
      station_code: "BE",
      station_name: "Bareilly",
      arriving_train: "13009",
      departing_train: "14205",
      scheduled_arrival: "2026-12-19T22:18:00+05:30",
      scheduled_departure: "2026-12-19T23:36:00+05:30",
      transfer_duration_min: 78,
      transfer_type: "different_platform",
      buffer_profile: { min: 15, typical: 25, max: 35 },
    },
    total_duration_min: 1915,
  },
  latest_status: null,
  data_age_min: null,
  expected_arrival: "2026-12-19T22:18:00+05:30",
  risk_status: "unavailable",
  risk_unavailable_reason: "Person 1 compiled delay distributions are not present.",
  risk_assessment: null,
  next_services: [
    {
      train_number: "19408",
      train_name: "Bsb Sbib Express",
      departure_station: "BE",
      arrival_station: "DLI",
      arrival_station_name: "Delhi",
      departure: "2026-12-20T01:15:00+05:30",
      arrival: "2026-12-20T06:05:00+05:30",
      duration_min: 290,
      wait_min: 177,
    },
  ],
  next_services_message: "Found 1 feasible onward service(s).",
  decision_deadline: "2026-12-20T01:00:00+05:30",
  decision_deadline_assumption: "Departure minus 15 min minimum buffer.",
  simulator: {
    mode: "normal",
    last_station: "HWH",
    latest_delay_min: 0,
    latest_reported_at: null,
    tick_count: 0,
    emitted_count: 0,
    latest_event: null,
    disruption_events: [],
  },
  evaluation_meta: {
    evaluation_count: 0,
    last_evaluated_at: null,
    last_evaluation_trigger: null,
  },
  alerts: [],
};

describe("RAAHI Web App", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("shows empty state and validates client-side station conflict", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify(HEALTH_OK), { status: 200 })),
    );

    render(<App />);
    expect(await screen.findByText(/3892 trains ready/i)).toBeInTheDocument();
    expect(screen.getByText(/No Journey Selected/i)).toBeInTheDocument();

    const originInput = screen.getByLabelText(/Origin Station Code/i);
    fireEvent.change(originInput, { target: { value: "BE" } });
    fireEvent.click(screen.getByRole("button", { name: /Validate & Track Journey/i }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      /Origin station and Transfer station must be different/i,
    );
  });

  it("creates a journey, displays unavailable risk honestly, and updates simulated stale status", async () => {
    const simResponse: SimulateResponse = {
      simulation: {
        mode: "jump",
        emitted: true,
        status_event: {
          series_key: "13009#2026-12-18",
          delay_min: 45,
          last_station: "LKO",
          reported_at: "2026-12-19T18:30:00+05:30",
          received_at: "2026-12-19T18:30:01+05:30",
          source: "simulated",
        },
        disruption_event: null,
        data_age_min: 42,
        note: "Emitted simulated status (jump): 45 min delay at LKO.",
      },
      trip: {
        ...SAMPLE_TRIP,
        latest_status: {
          series_key: "13009#2026-12-18",
          delay_min: 45,
          last_station: "LKO",
          reported_at: "2026-12-19T18:30:00+05:30",
          received_at: "2026-12-19T18:30:01+05:30",
          source: "simulated",
        },
        data_age_min: 42,
      },
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/health")) {
        return new Response(JSON.stringify(HEALTH_OK), { status: 200 });
      }
      if (url.endsWith("/api/trips")) {
        return new Response(JSON.stringify(SAMPLE_TRIP), { status: 201 });
      }
      if (url.endsWith("/simulate")) {
        return new Response(JSON.stringify(simResponse), { status: 200 });
      }
      return new Response(JSON.stringify({ error: "NOT_FOUND" }), { status: 404 });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    await screen.findByText(/3892 trains ready/i);

    fireEvent.click(screen.getByRole("button", { name: /Validate & Track Journey/i }));

    expect(await screen.findByText(/Journey HWH → BE → DLI/i)).toBeInTheDocument();
    expect(
      screen.getByText(/Person 1 compiled delay distributions are not present/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/2026-12-20 01:00 IST/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Inject Delay Spike/i }));

    await waitFor(() => {
      expect(screen.getByText(/SIMULATED DATA/i)).toBeInTheDocument();
      expect(screen.getByText(/STALE FEED \(42 min old\)/i)).toBeInTheDocument();
    });
  });

  it("shows API error banner and unavailable timetable state cleanly", async () => {
    const degradedHealth: HealthResponse = {
      ...HEALTH_OK,
      status: "degraded",
      timetable: { ...HEALTH_OK.timetable, available: false, train_count: 0 },
    };

    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify(degradedHealth), { status: 200 })),
    );

    render(<App />);
    expect(
      await screen.findByText(/Timetable dataset is currently unavailable/i),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /Validate & Track Journey/i }),
    ).toBeDisabled();
  });

  it("shows loading state and backend API validation error on trip submit failure", async () => {
    let resolveTrip!: (res: Response) => void;
    const tripPromise = new Promise<Response>((resolve) => {
      resolveTrip = resolve;
    });

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/api/health")) {
          return Promise.resolve(new Response(JSON.stringify(HEALTH_OK), { status: 200 }));
        }
        return tripPromise;
      }),
    );

    render(<App />);
    await screen.findByText(/3892 trains ready/i);

    fireEvent.click(screen.getByRole("button", { name: /Validate & Track Journey/i }));
    expect(
      await screen.findByText(/Validating both legs against the railway timetable/i),
    ).toBeInTheDocument();

    resolveTrip(
      new Response(
        JSON.stringify({ error: "TRAIN_NOT_FOUND", message: "Train A does not exist" }),
        { status: 422 },
      ),
    );

    expect(await screen.findByRole("alert")).toHaveTextContent(
      /TRAIN_NOT_FOUND: Train A does not exist/i,
    );
  });

  it("resets SimulatorPanel state when a new trip is created", async () => {
    const trip1 = { ...SAMPLE_TRIP, trip_id: "trip-one" };
    const trip2 = { ...SAMPLE_TRIP, trip_id: "trip-two" };
    const simResponse: SimulateResponse = {
      simulation: {
        mode: "jump",
        emitted: true,
        status_event: {
          series_key: "13009#2026-12-18",
          delay_min: 45,
          last_station: "HWH",
          reported_at: "2026-12-19T19:33:00+05:30",
          received_at: "2026-12-19T19:33:01+05:30",
          source: "simulated",
        },
        disruption_event: null,
        data_age_min: 0,
        note: "Emitted simulated status (jump): 45 min delay at HWH.",
      },
      trip: {
        ...trip1,
        evaluated_at: "2026-12-19T19:33:00+05:30",
        simulator: { ...trip1.simulator, tick_count: 1, emitted_count: 1 },
      },
    };

    let createCount = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/api/health")) {
          return new Response(JSON.stringify(HEALTH_OK), { status: 200 });
        }
        if (url.endsWith("/api/trips")) {
          createCount += 1;
          return new Response(JSON.stringify(createCount === 1 ? trip1 : trip2), {
            status: 201,
          });
        }
        if (url.endsWith("/simulate")) {
          return new Response(JSON.stringify(simResponse), { status: 200 });
        }
        return new Response("{}", { status: 404 });
      }),
    );

    render(<App />);
    await screen.findByText(/3892 trains ready/i);

    fireEvent.click(screen.getByRole("button", { name: /Validate & Track Journey/i }));
    await screen.findByText(/Trip ID: trip-one/i);

    const delayInput = screen.getByLabelText(/Injected Delay Delta/i) as HTMLInputElement;
    fireEvent.change(delayInput, { target: { value: "75" } });
    fireEvent.click(screen.getByRole("button", { name: /Inject Delay Spike/i }));
    await screen.findByText(/Emitted simulated status \(jump\)/i);
    expect(screen.getByRole("button", { name: /Run Jump Tick/i })).toHaveClass("btn-primary");

    // Submit a second trip: SimulatorPanel state, delay input, mode, clock, & note must reset cleanly.
    fireEvent.click(screen.getByRole("button", { name: /Validate & Track Journey/i }));
    await screen.findByText(/Trip ID: trip-two/i);
    expect(
      screen.queryByText(/Emitted simulated status \(jump\)/i),
    ).not.toBeInTheDocument();
    expect((screen.getByLabelText(/Injected Delay Delta/i) as HTMLInputElement).value).toBe("45");
    expect(screen.getByRole("button", { name: /Run Normal Tick/i })).toHaveClass("btn-primary");
  });

  it("fills target station input on search result click and shows search errors", async () => {
    let shouldFail = false;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/api/health")) {
          return new Response(JSON.stringify(HEALTH_OK), { status: 200 });
        }
        if (url.includes("/api/stations")) {
          if (shouldFail) {
            throw new Error("Station API unreachable");
          }
          return new Response(
            JSON.stringify({
              stations: [
                {
                  station_code: "LKO",
                  station_name: "Lucknow",
                  alternate_names: [],
                  zone: "NR",
                  train_count: 296,
                  ambiguous_name: true,
                },
              ],
            }),
            { status: 200 },
          );
        }
        return new Response("{}", { status: 404 });
      }),
    );

    render(<App />);
    await screen.findByText(/3892 trains ready/i);

    fireEvent.change(screen.getByLabelText(/Apply station selection to/i), {
      target: { value: "transfer" },
    });
    fireEvent.change(screen.getByLabelText(/Lookup station code/i), {
      target: { value: "Lucknow" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Search Stations/i }));

    const resultBtn = await screen.findByRole("button", { name: /LKO — Lucknow/i });
    fireEvent.click(resultBtn);
    expect(
      (screen.getByLabelText(/Transfer Station Code/i) as HTMLInputElement).value,
    ).toBe("LKO");

    shouldFail = true;
    fireEvent.click(screen.getByRole("button", { name: /Search Stations/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /Station API unreachable/i,
    );
  });

  it("displays empty recovery results, recorded status events, and refreshes trip via GET", async () => {
    const emptyRecoveryTrip: TripResponse = {
      ...SAMPLE_TRIP,
      trip_id: "trip-empty-rec",
      next_services: [],
      next_services_message: "None found: no feasible onward service from BE to DLI within 12h.",
      decision_deadline: null,
      decision_deadline_assumption:
        "No decision deadline available because no feasible recovery service was found.",
    };
    const refreshedTrip: TripResponse = {
      ...emptyRecoveryTrip,
      evaluated_at: "2026-12-19T20:00:00+05:30",
      latest_status: {
        series_key: "13009#2026-12-18",
        delay_min: 15,
        last_station: "HWH",
        reported_at: "2026-12-19T19:45:00+05:30",
        received_at: "2026-12-19T19:45:01+05:30",
        source: "simulated",
      },
      data_age_min: 15,
      simulator: {
        ...emptyRecoveryTrip.simulator,
        storage_mode: "in_memory",
        status_events: [
          {
            series_key: "13009#2026-12-18",
            delay_min: 15,
            last_station: "HWH",
            reported_at: "2026-12-19T19:45:00+05:30",
            received_at: "2026-12-19T19:45:01+05:30",
            source: "simulated",
          },
        ],
      },
    };

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith("/api/health")) {
          return new Response(JSON.stringify(HEALTH_OK), { status: 200 });
        }
        if (url.endsWith("/api/trips") && init?.method === "POST") {
          return new Response(JSON.stringify(emptyRecoveryTrip), { status: 201 });
        }
        if (url.endsWith("/api/trips/trip-empty-rec")) {
          return new Response(JSON.stringify(refreshedTrip), { status: 200 });
        }
        return new Response("{}", { status: 404 });
      }),
    );

    render(<App />);
    await screen.findByText(/3892 trains ready/i);

    fireEvent.click(screen.getByRole("button", { name: /Validate & Track Journey/i }));
    expect(
      await screen.findByText(/None found: no feasible onward service from BE to DLI/i),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/No decision deadline available because no feasible recovery service was found/i),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Refresh Trip/i }));
    expect(await screen.findByText(/Recorded Simulated Status Events \(1\)/i)).toBeInTheDocument();
    expect(screen.getByText(/Evaluated at: 2026-12-19 20:00 IST/i)).toBeInTheDocument();
  });

  it("prevents stale refresh from overwriting a newly created trip and validates delay input", async () => {
    const trip1 = { ...SAMPLE_TRIP, trip_id: "trip-first" };
    const trip2 = { ...SAMPLE_TRIP, trip_id: "trip-second" };
    let resolveSlowRefresh!: (res: Response) => void;
    const slowRefreshPromise = new Promise<Response>((resolve) => {
      resolveSlowRefresh = resolve;
    });

    let postCount = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith("/api/health")) {
          return Promise.resolve(new Response(JSON.stringify(HEALTH_OK), { status: 200 }));
        }
        if (url.endsWith("/api/trips") && init?.method === "POST") {
          postCount += 1;
          return Promise.resolve(
            new Response(JSON.stringify(postCount === 1 ? trip1 : trip2), { status: 201 }),
          );
        }
        if (url.endsWith("/api/trips/trip-first")) {
          return slowRefreshPromise;
        }
        return Promise.resolve(new Response("{}", { status: 404 }));
      }),
    );

    render(<App />);
    await screen.findByText(/3892 trains ready/i);

    fireEvent.click(screen.getByRole("button", { name: /Validate & Track Journey/i }));
    await screen.findByText(/Trip ID: trip-first/i);

    // Invalid decimal injected delay triggers visible SimulatorPanel error
    const delayInput = screen.getByLabelText(/Injected Delay Delta/i) as HTMLInputElement;
    fireEvent.change(delayInput, { target: { value: "12.5" } });
    fireEvent.click(screen.getByRole("button", { name: /Inject Delay Spike/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /Injected delay delta must be a whole number of minutes/i,
    );

    // Start refresh on trip-first, then immediately create trip-second before refresh resolves
    fireEvent.click(screen.getByRole("button", { name: /Refresh Trip/i }));
    fireEvent.click(screen.getByRole("button", { name: /Validate & Track Journey/i }));
    await screen.findByText(/Trip ID: trip-second/i);

    resolveSlowRefresh(new Response(JSON.stringify(trip1), { status: 200 }));
    await waitFor(() => {
      expect(screen.getByText(/Trip ID: trip-second/i)).toBeInTheDocument();
      expect(screen.queryByText(/Trip ID: trip-first/i)).not.toBeInTheDocument();
    });
  });

  it("displays evaluation_error instead of old risk, same_times_as alternatives, timetable warnings, and [SIMULATED] alerts", async () => {
    const tripWithAwsState: TripResponse = {
      ...SAMPLE_TRIP,
      trip_id: "trip-aws1",
      risk_status: "error",
      risk_assessment: {
        transfer_id: "xfer-trip-aws1",
        data_age_min: 5,
        staleness_state: "fresh",
        slack_typ_min: 20,
        slack_pess_min: 5,
        p_miss_typ: 0.2,
        p_miss_pess: 0.6,
        sample_count_n: 50,
        quantiles: {},
        fallback_level: "exact",
        risk_label: "RED",
        reasons: ["Old cached assessment"],
        assumptions: {},
        scenario_applied: false,
        is_simulated: true,
        data_timestamp: "2026-12-19T21:00:00+05:30",
      },
      evaluation_error: "RuntimeError: compiled risk distributions missing on S3",
      timetable_warnings: ["Train 17029 had duplicate stop HG repaired."],
      next_services: [
        {
          ...SAMPLE_TRIP.next_services[0],
          same_times_as: ["20940"],
        },
      ],
    };

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith("/api/health")) {
          return new Response(JSON.stringify(HEALTH_OK), { status: 200 });
        }
        if (url.endsWith("/api/trips") && init?.method === "POST") {
          return new Response(JSON.stringify(tripWithAwsState), { status: 201 });
        }
        if (url.endsWith("/api/trips/trip-aws1/alerts")) {
          return new Response(
            JSON.stringify({
              trip_id: "trip-aws1",
              count: 2,
              source: "dynamodb",
              alerts: [
                {
                  sent_at: "2026-12-19T20:00:00+05:30",
                  level: "YELLOW",
                  kind: "escalation",
                  message: "Earlier warning",
                  delivery_status: "published",
                  is_simulated: true,
                },
                {
                  sent_at: "2026-12-19T21:05:00+05:30",
                  level: "RED",
                  kind: "escalation",
                  subject: "RAAHI RED: 13009 to 14205 at BE",
                  message: "Switch now.",
                  delivery_status: "published",
                  is_simulated: true,
                },
              ],
            }),
            { status: 200 },
          );
        }
        return new Response("{}", { status: 404 });
      }),
    );

    render(<App />);
    await screen.findByText(/3892 trains ready/i);
    fireEvent.click(screen.getByRole("button", { name: /Validate & Track Journey/i }));

    expect(
      await screen.findByText(/Evaluator Error:/i),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/compiled risk distributions missing on S3/i),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Old cached assessment/i)).not.toBeInTheDocument();
    expect(screen.getByText(/or 20940/i)).toBeInTheDocument();
    expect(screen.getByText(/Train 17029 had duplicate stop HG repaired/i)).toBeInTheDocument();
    expect(
      await screen.findByText(/\[SIMULATED\] RAAHI RED: 13009 to 14205 at BE/i),
    ).toBeInTheDocument();
  });

  it("shows alert history loading and error states honestly", async () => {
    let resolveAlerts!: (res: Response) => void;
    const alertsPromise = new Promise<Response>((resolve) => {
      resolveAlerts = resolve;
    });

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith("/api/health")) {
          return Promise.resolve(new Response(JSON.stringify(HEALTH_OK), { status: 200 }));
        }
        if (url.endsWith("/api/trips") && init?.method === "POST") {
          return Promise.resolve(
            new Response(JSON.stringify({ ...SAMPLE_TRIP, trip_id: "trip-alerts-ui" }), {
              status: 201,
            }),
          );
        }
        if (url.endsWith("/api/trips/trip-alerts-ui/alerts")) {
          return alertsPromise;
        }
        return Promise.resolve(new Response("{}", { status: 404 }));
      }),
    );

    render(<App />);
    await screen.findByText(/3892 trains ready/i);
    fireEvent.click(screen.getByRole("button", { name: /Validate & Track Journey/i }));

    expect(await screen.findByText(/Loading alert history.../i)).toBeInTheDocument();

    resolveAlerts(
      new Response(
        JSON.stringify({
          error: "ALERTS_UPSTREAM_ERROR",
          message: "Upstream alerts endpoint returned HTTP 503: Lambda timeout",
        }),
        { status: 502 },
      ),
    );

    expect(
      await screen.findByText(/Alert history unavailable: ALERTS_UPSTREAM_ERROR:/i),
    ).toBeInTheDocument();
  });

  it("displays risk confidence label and text when present and tolerates missing confidence", async () => {
    const tripWithConfidence: TripResponse = {
      ...SAMPLE_TRIP,
      trip_id: "trip-conf",
      risk_status: "available",
      risk_assessment: {
        transfer_id: "xfer-trip-conf",
        data_age_min: 4,
        staleness_state: "fresh",
        slack_typ_min: 18,
        slack_pess_min: 8,
        p_miss_typ: 0.18,
        p_miss_pess: 0.42,
        sample_count_n: 30,
        quantiles: {},
        fallback_level: "train_pair",
        risk_label: "ORANGE",
        reasons: ["pessimistic P(miss) 42% is at least 30%"],
        assumptions: {},
        scenario_applied: false,
        is_simulated: true,
        data_timestamp: "2026-12-19T21:00:00+05:30",
        confidence: {
          label: "strong",
          text: "Based on 30 past runs of this train on this stretch (Sep 2024).",
        },
      },
    };
    const tripWithoutConfidence: TripResponse = {
      ...tripWithConfidence,
      trip_id: "trip-no-conf",
      risk_assessment: {
        ...tripWithConfidence.risk_assessment!,
        confidence: null,
      },
    };

    let postCount = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith("/api/health")) {
          return new Response(JSON.stringify(HEALTH_OK), { status: 200 });
        }
        if (url.endsWith("/api/trips") && init?.method === "POST") {
          postCount += 1;
          return new Response(
            JSON.stringify(postCount === 1 ? tripWithConfidence : tripWithoutConfidence),
            { status: 201 },
          );
        }
        return new Response("{}", { status: 404 });
      }),
    );

    render(<App />);
    await screen.findByText(/3892 trains ready/i);

    fireEvent.click(screen.getByRole("button", { name: /Validate & Track Journey/i }));
    expect(await screen.findByText(/Risk: ORANGE/i)).toBeInTheDocument();
    expect(screen.getByTestId("risk-confidence")).toHaveTextContent(
      /Confidence:\s*strong\s*—\s*Based on 30 past runs of this train/i,
    );

    fireEvent.click(screen.getByRole("button", { name: /Validate & Track Journey/i }));
    await screen.findByText(/Trip ID: trip-no-conf/i);
    expect(screen.getByText(/Risk: ORANGE/i)).toBeInTheDocument();
    expect(screen.queryByTestId("risk-confidence")).not.toBeInTheDocument();
  });

  it("shows 'No updates yet' instead of STALE FEED before first update and integrates POST /api/risk slider", async () => {
    const silentNoStatusTrip: TripResponse = {
      ...SAMPLE_TRIP,
      trip_id: "trip-slider1",
      latest_status: null,
      data_age_min: null,
      risk_status: "available",
      risk_assessment: {
        transfer_id: "xfer-trip-slider1",
        data_age_min: null,
        staleness_state: "silent",
        slack_typ_min: 53,
        slack_pess_min: 23,
        p_miss_typ: 0.02,
        p_miss_pess: 0.09,
        sample_count_n: 30,
        quantiles: {},
        fallback_level: "train_pair",
        risk_label: "GREEN",
        reasons: ["On baseline schedule"],
        assumptions: {},
        scenario_applied: false,
        is_simulated: false,
        data_timestamp: null,
        confidence: { label: "strong", text: "Based on 30 past runs." },
      },
    };

    const capturedRiskBodies: Array<Record<string, unknown>> = [];
    let failMode: "none" | "artifacts" | "bad_request" | "race" = "none";
    let resolveSlowRisk!: (res: Response) => void;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith("/api/health")) {
          return new Response(JSON.stringify(HEALTH_OK), { status: 200 });
        }
        if (url.endsWith("/api/trips") && init?.method === "POST") {
          return new Response(JSON.stringify(silentNoStatusTrip), { status: 201 });
        }
        if (url.endsWith("/api/risk") && init?.method === "POST") {
          const parsed = JSON.parse(String(init.body || "{}")) as Record<string, unknown>;
          capturedRiskBodies.push(parsed);
          if (failMode === "bad_request") {
            return new Response(
              JSON.stringify({
                error: "INVALID_WHAT_IF_DELAY",
                message: "what_if_delay_min must be between 0 and 720.",
              }),
              { status: 400 },
            );
          }
          if (failMode === "artifacts") {
            return new Response(
              JSON.stringify({
                error: "ARTIFACTS_UNAVAILABLE",
                message: "Delay history is not loaded; try again shortly.",
              }),
              { status: 503 },
            );
          }
          if (failMode === "race") {
            return new Promise<Response>((resolve) => {
              resolveSlowRisk = resolve;
            });
          }
          const delayMin = Number(parsed.what_if_delay_min ?? 0);
          return new Response(
            JSON.stringify({
              risk: {
                transfer_id: "xfer-trip-slider1",
                data_age_min: null,
                staleness_state: "silent",
                slack_typ_min: -12,
                slack_pess_min: -42,
                p_miss_typ: null,
                p_miss_pess: null,
                sample_count_n: 0,
                quantiles: {},
                fallback_level: null,
                risk_label: "RED",
                reasons: [`Scenario adds ${delayMin} min to expected arrival.`],
                assumptions: {},
                scenario_applied: delayMin > 0,
                is_simulated: delayMin > 0,
                data_timestamp: null,
                confidence: { label: "none", text: "Not enough past trips." },
              },
              inputs: {
                what_if_delay_min: delayMin,
                now: silentNoStatusTrip.evaluated_at,
                status_source: "none",
                buffer_profile: { min: 15, typical: 25, max: 35 },
              },
            }),
            { status: 200 },
          );
        }
        return new Response("{}", { status: 404 });
      }),
    );

    render(<App />);
    await screen.findByText(/3892 trains ready/i);
    fireEvent.click(screen.getByRole("button", { name: /Validate & Track Journey/i }));

    expect(await screen.findByText(/Trip ID: trip-slider1/i)).toBeInTheDocument();
    // Before any status update: show "No updates yet", never STALE FEED (? min old), never delayed at HWH
    expect(screen.getAllByText(/No updates yet/i).length).toBeGreaterThanOrEqual(1);
    expect(screen.queryByText(/STALE FEED/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/delayed at HWH/i)).not.toBeInTheDocument();

    // Slide to +65 min -> debounced 300ms call to POST /api/risk
    const slider = screen.getByLabelText(/Additional Hypothetical Delay/i) as HTMLInputElement;
    fireEvent.change(slider, { target: { value: "65" } });

    await waitFor(
      () => {
        expect(capturedRiskBodies.length).toBe(1);
      },
      { timeout: 1500 },
    );

    const req = capturedRiskBodies[0];
    expect(req.what_if_delay_min).toBe(65);
    expect(req.trip_id).toBeUndefined();
    expect(req.scenario_extra_delay_min).toBeUndefined();
    expect(req.now).toBe(silentNoStatusTrip.evaluated_at);
    expect(req.status).toBeNull();

    // Shows hypothetical RED + [SIMULATED] + null probability fallback to slack separately from Original GREEN
    expect(await screen.findByText(/Hypothetical Risk Assessment \(\+65 min\)/i)).toBeInTheDocument();
    expect(screen.getByText(/Original Risk Assessment/i)).toBeInTheDocument();
    expect(screen.getByText(/\[SIMULATED\] SCENARIO/i)).toBeInTheDocument();
    expect(screen.getByText(/Miss probabilities unavailable for this route/i)).toBeInTheDocument();
    expect(screen.getByText(/-12 min \/ -42 min/i)).toBeInTheDocument();

    // 400 validation error surfaces error banner cleanly
    failMode = "bad_request";
    fireEvent.click(screen.getByRole("button", { name: /Evaluate Scenario/i }));
    expect(
      await screen.findByText(/INVALID_WHAT_IF_DELAY: what_if_delay_min must be between 0 and 720/i),
    ).toBeInTheDocument();

    // 503 ARTIFACTS_UNAVAILABLE displays honest unavailable error without fake probabilities
    failMode = "artifacts";
    fireEvent.change(slider, { target: { value: "90" } });
    expect(
      await screen.findByText(/Risk service unavailable \(ARTIFACTS_UNAVAILABLE\)/i, {}, { timeout: 1500 }),
    ).toBeInTheDocument();

    // Stale async response cancelled on new request (never overwrites)
    failMode = "race";
    fireEvent.click(screen.getByRole("button", { name: /Evaluate Scenario/i }));
    failMode = "none";
    fireEvent.change(slider, { target: { value: "120" } });
    await waitFor(() => expect(capturedRiskBodies.length).toBe(5), { timeout: 1500 });
    resolveSlowRisk(
      new Response(
        JSON.stringify({
          risk: { ...silentNoStatusTrip.risk_assessment, risk_label: "YELLOW" },
          inputs: {
            what_if_delay_min: 90,
            now: silentNoStatusTrip.evaluated_at,
            status_source: "none",
            buffer_profile: { min: 15, typical: 25, max: 35 },
          },
        }),
        { status: 200 },
      ),
    );
    expect(
      await screen.findByText(/Hypothetical Risk Assessment \(\+120 min\)/i),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Hypothetical Risk Assessment \(\+90 min\)/i)).not.toBeInTheDocument();
  });

  it("displays backend disconnected and browser offline states honestly", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new TypeError("Failed to fetch");
      }),
    );

    render(<App />);
    expect(
      await screen.findByText(/Backend API disconnected: could not reach the RAAHI server/i),
    ).toBeInTheDocument();

    fireEvent(window, new Event("offline"));
    expect(
      await screen.findByText(/Browser offline: UI shell is running locally/i),
    ).toBeInTheDocument();
  });

  it("supports Mode B RAPTOR search, per-transfer worst-case /api/risk, slack fallback, and 2-leg-only monitoring handoff", async () => {
    const planPayload = {
      origin_station: "HWH",
      origin_name: "Howrah",
      destination_station: "DLI",
      destination_name: "Delhi",
      travel_date: "2026-12-18",
      departure_after: "2026-12-18T00:00:00+05:30",
      max_transfers: 2,
      transfer_type: "different_platform",
      buffer_profile: { min: 15, typical: 25, max: 35 },
      count: 3,
      message: "Found 3 feasible journey candidate(s) from HWH to DLI on 2026-12-18.",
      candidates: [
        {
          candidate_id: "cand-2leg",
          rank: 1,
          travel_date: "2026-12-18",
          origin_station: "HWH",
          destination_station: "DLI",
          departure_time: "2026-12-18T08:00:00+05:30",
          arrival_time: "2026-12-19T04:20:00+05:30",
          total_duration_min: 1220,
          transfer_count: 1,
          legs: [
            {
              train_number: "13009",
              train_name: "Doon Express",
              series_key: "13009#2026-12-18",
              origin_station: "HWH",
              origin_name: "Howrah",
              destination_station: "BE",
              destination_name: "Bareilly",
              origin_travel_date: "2026-12-18",
              scheduled_departure: "2026-12-18T08:00:00+05:30",
              scheduled_arrival: "2026-12-18T22:18:00+05:30",
              duration_min: 858,
              origin_stop_seq: 1,
              destination_stop_seq: 3,
              distance_km: 1215,
            },
            {
              train_number: "14205",
              train_name: "Ayodhya Express",
              series_key: "14205#2026-12-18",
              origin_station: "BE",
              origin_name: "Bareilly",
              destination_station: "DLI",
              destination_name: "Delhi",
              origin_travel_date: "2026-12-18",
              scheduled_departure: "2026-12-18T23:36:00+05:30",
              scheduled_arrival: "2026-12-19T04:20:00+05:30",
              duration_min: 284,
              origin_stop_seq: 2,
              destination_stop_seq: 3,
              distance_km: 244,
            },
          ],
          transfers: [
            {
              transfer_id: "xfer-cand1",
              station_code: "BE",
              station_name: "Bareilly",
              arriving_train: "13009",
              departing_train: "14205",
              scheduled_arrival: "2026-12-18T22:18:00+05:30",
              scheduled_departure: "2026-12-18T23:36:00+05:30",
              transfer_duration_min: 78,
              transfer_type: "different_platform",
              buffer_profile: { min: 15, typical: 25, max: 35 },
              slack_above_min_min: 63,
              buffer_reliability: "comfortable",
            },
          ],
          min_buffer_slack_min: 63,
          buffer_reliability: "comfortable",
          ranking_score: 45,
          monitoring_eligible: true,
          monitoring_reason: "Eligible for two-leg monitoring via POST /api/trips.",
          handoff_payload: {
            train_a: "13009",
            origin_station: "HWH",
            transfer_station: "BE",
            train_b: "14205",
            destination_station: "DLI",
            travel_date: "2026-12-18",
            transfer_type: "different_platform",
            allow_next_day_transfer: false,
            b_departure_date: "2026-12-18",
          },
        },
        {
          candidate_id: "cand-3leg",
          rank: 2,
          travel_date: "2026-12-18",
          origin_station: "HWH",
          destination_station: "DLI",
          departure_time: "2026-12-18T07:00:00+05:30",
          arrival_time: "2026-12-19T06:00:00+05:30",
          total_duration_min: 1380,
          transfer_count: 2,
          legs: [
            {
              train_number: "16001",
              train_name: "Leg One",
              series_key: "16001#2026-12-18",
              origin_station: "HWH",
              origin_name: "Howrah",
              destination_station: "PNBE",
              destination_name: "Patna",
              origin_travel_date: "2026-12-18",
              scheduled_departure: "2026-12-18T07:00:00+05:30",
              scheduled_arrival: "2026-12-18T10:00:00+05:30",
              duration_min: 180,
              origin_stop_seq: 1,
              destination_stop_seq: 2,
              distance_km: 530,
            },
            {
              train_number: "16002",
              train_name: "Leg Two",
              series_key: "16002#2026-12-18",
              origin_station: "PNBE",
              origin_name: "Patna",
              destination_station: "CNB",
              destination_name: "Kanpur",
              origin_travel_date: "2026-12-18",
              scheduled_departure: "2026-12-18T10:40:00+05:30",
              scheduled_arrival: "2026-12-18T14:00:00+05:30",
              duration_min: 200,
              origin_stop_seq: 1,
              destination_stop_seq: 2,
              distance_km: 450,
            },
            {
              train_number: "16003",
              train_name: "Leg Three",
              series_key: "16003#2026-12-18",
              origin_station: "CNB",
              origin_name: "Kanpur",
              destination_station: "DLI",
              destination_name: "Delhi",
              origin_travel_date: "2026-12-18",
              scheduled_departure: "2026-12-18T14:20:00+05:30",
              scheduled_arrival: "2026-12-19T06:00:00+05:30",
              duration_min: 940,
              origin_stop_seq: 1,
              destination_stop_seq: 2,
              distance_km: 440,
            },
          ],
          transfers: [
            {
              transfer_id: "xfer-cand2-a",
              station_code: "PNBE",
              station_name: "Patna",
              arriving_train: "16001",
              departing_train: "16002",
              scheduled_arrival: "2026-12-18T10:00:00+05:30",
              scheduled_departure: "2026-12-18T10:40:00+05:30",
              transfer_duration_min: 40,
              transfer_type: "different_platform",
              buffer_profile: { min: 15, typical: 25, max: 35 },
              slack_above_min_min: 25,
              buffer_reliability: "comfortable",
            },
            {
              transfer_id: "xfer-cand2-b",
              station_code: "CNB",
              station_name: "Kanpur",
              arriving_train: "16002",
              departing_train: "16003",
              scheduled_arrival: "2026-12-18T14:00:00+05:30",
              scheduled_departure: "2026-12-18T14:20:00+05:30",
              transfer_duration_min: 20,
              transfer_type: "different_platform",
              buffer_profile: { min: 15, typical: 25, max: 35 },
              slack_above_min_min: 5,
              buffer_reliability: "tight",
            },
          ],
          min_buffer_slack_min: 5,
          buffer_reliability: "tight",
          ranking_score: 210,
          monitoring_eligible: false,
          monitoring_reason: "Multi-transfer (3-leg) journey cannot be sent directly to two-leg monitoring.",
          handoff_payload: null,
        },
        {
          candidate_id: "cand-direct",
          rank: 3,
          travel_date: "2026-12-18",
          origin_station: "HWH",
          destination_station: "DLI",
          departure_time: "2026-12-18T06:00:00+05:30",
          arrival_time: "2026-12-19T08:00:00+05:30",
          total_duration_min: 1560,
          transfer_count: 0,
          legs: [
            {
              train_number: "12301",
              train_name: "Direct Slow",
              series_key: "12301#2026-12-18",
              origin_station: "HWH",
              origin_name: "Howrah",
              destination_station: "DLI",
              destination_name: "Delhi",
              origin_travel_date: "2026-12-18",
              scheduled_departure: "2026-12-18T06:00:00+05:30",
              scheduled_arrival: "2026-12-19T08:00:00+05:30",
              duration_min: 1560,
              origin_stop_seq: 1,
              destination_stop_seq: 2,
              distance_km: 1450,
            },
          ],
          transfers: [],
          min_buffer_slack_min: null,
          buffer_reliability: "direct",
          ranking_score: 300,
          monitoring_eligible: false,
          monitoring_reason: "Direct single-train journey has no transfer connection to monitor.",
          handoff_payload: null,
        },
      ],
    };

    const createdTripPosts: Array<Record<string, unknown>> = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith("/api/health")) {
          return new Response(JSON.stringify(HEALTH_OK), { status: 200 });
        }
        if (url.endsWith("/api/journeys/plan") && init?.method === "POST") {
          return new Response(JSON.stringify(planPayload), { status: 200 });
        }
        if (url.endsWith("/api/risk") && init?.method === "POST") {
          const parsed = JSON.parse(String(init.body || "{}")) as {
            transfer: { transfer_id: string };
          };
          const xferId = parsed.transfer.transfer_id;
          if (xferId === "xfer-cand1") {
            return new Response(
              JSON.stringify({
                risk: {
                  transfer_id: xferId,
                  data_age_min: null,
                  staleness_state: "silent",
                  slack_typ_min: 18,
                  slack_pess_min: 2,
                  p_miss_typ: 0.14,
                  p_miss_pess: 0.31,
                  sample_count_n: 22,
                  quantiles: {},
                  fallback_level: "train_pair",
                  risk_label: "ORANGE",
                  reasons: ["Baseline tightness"],
                  assumptions: {},
                  scenario_applied: false,
                  is_simulated: false,
                  data_timestamp: null,
                  confidence: { label: "strong", text: "Based on 22 past runs." },
                },
                inputs: {
                  what_if_delay_min: 0,
                  now: "2026-12-18T12:00:00+05:30",
                  status_source: "none",
                  buffer_profile: { min: 15, typical: 25, max: 35 },
                },
              }),
              { status: 200 },
            );
          }
          if (xferId === "xfer-cand2-a") {
            return new Response(
              JSON.stringify({
                risk: {
                  transfer_id: xferId,
                  data_age_min: null,
                  staleness_state: "silent",
                  slack_typ_min: 15,
                  slack_pess_min: 5,
                  p_miss_typ: 0.04,
                  p_miss_pess: 0.11,
                  sample_count_n: 12,
                  quantiles: {},
                  fallback_level: "station_horizon_delay",
                  risk_label: "GREEN",
                  reasons: ["Low delay history"],
                  assumptions: {},
                  scenario_applied: false,
                  is_simulated: false,
                  data_timestamp: null,
                  confidence: { label: "moderate", text: "Based on 12 station runs." },
                },
                inputs: {
                  what_if_delay_min: 0,
                  now: "2026-12-18T12:00:00+05:30",
                  status_source: "none",
                  buffer_profile: { min: 15, typical: 25, max: 35 },
                },
              }),
              { status: 200 },
            );
          }
          return new Response(
            JSON.stringify({
              risk: {
                transfer_id: xferId,
                data_age_min: null,
                staleness_state: "silent",
                slack_typ_min: -5,
                slack_pess_min: -35,
                p_miss_typ: null,
                p_miss_pess: null,
                sample_count_n: 0,
                quantiles: {},
                fallback_level: null,
                risk_label: "RED",
                reasons: ["Insufficient buffer at Kanpur"],
                assumptions: {},
                scenario_applied: false,
                is_simulated: false,
                data_timestamp: null,
                confidence: { label: "none", text: "Not enough historical samples." },
              },
              inputs: {
                what_if_delay_min: 0,
                now: "2026-12-18T12:00:00+05:30",
                status_source: "none",
                buffer_profile: { min: 15, typical: 25, max: 35 },
              },
            }),
            { status: 200 },
          );
        }
        if (url.endsWith("/api/trips") && init?.method === "POST") {
          createdTripPosts.push(JSON.parse(String(init.body || "{}")) as Record<string, unknown>);
          return new Response(JSON.stringify(SAMPLE_TRIP), { status: 201 });
        }
        if (url.endsWith(`/api/trips/${SAMPLE_TRIP.trip_id}/alerts`)) {
          return new Response(
            JSON.stringify({ trip_id: SAMPLE_TRIP.trip_id, count: 0, alerts: [] }),
            { status: 200 },
          );
        }
        return new Response("{}", { status: 404 });
      }),
    );

    render(<App />);
    await screen.findByText(/3892 trains ready/i);

    fireEvent.click(screen.getByRole("tab", { name: /Mode B: Find Trains/i }));
    fireEvent.click(screen.getByRole("button", { name: /Find Routes/i }));

    expect(await screen.findByText(/Planned Routes: HWH → DLI \(3\)/i)).toBeInTheDocument();

    // Per-transfer worst-case journey risk categories: ORANGE for 2-leg, RED (worst of GREEN/RED) for 3-leg, Direct for 0-transfer
    expect(await screen.findByText(/Journey Risk: ORANGE/i)).toBeInTheDocument();
    expect(await screen.findByText(/Journey Risk: RED/i)).toBeInTheDocument();
    expect(screen.getByText(/Direct \(no transfer risk\)/i)).toBeInTheDocument();

    // Null probability fallback uses schedule slack and displays confidence
    expect(screen.getByText(/-5 min \/ -35 min/i)).toBeInTheDocument();
    expect(screen.getByText(/Based on 22 past runs\./i)).toBeInTheDocument();

    // Only eligible 2-leg candidate exposes Monitor button; 3-leg and 0-transfer stay blocked
    const monitorButtons = screen.getAllByRole("button", { name: /Monitor This Two-Leg Trip/i });
    expect(monitorButtons).toHaveLength(1);
    expect(screen.getAllByText(/Not eligible for 2-leg monitoring/i)).toHaveLength(2);

    fireEvent.click(monitorButtons[0]);
    expect(await screen.findByText(/Trip ID: trip-demo1/i)).toBeInTheDocument();
    expect(createdTripPosts).toHaveLength(1);
    expect(createdTripPosts[0].train_a).toBe("13009");
    expect(createdTripPosts[0].train_b).toBe("14205");
  });

  it("shows empty Mode B no-route banner and uses risk only as a tie-breaker", async () => {
    const tiedPlan = {
      origin_station: "HWH",
      origin_name: "Howrah",
      destination_station: "DLI",
      destination_name: "Delhi",
      travel_date: "2026-12-18",
      departure_after: "2026-12-18T00:00:00+05:30",
      max_transfers: 2,
      transfer_type: "different_platform",
      buffer_profile: { min: 15, typical: 25, max: 35 },
      count: 2,
      message: "Found 2 feasible journey candidate(s).",
      candidates: [
        {
          candidate_id: "cand-tie-red",
          rank: 1,
          travel_date: "2026-12-18",
          origin_station: "HWH",
          destination_station: "DLI",
          departure_time: "2026-12-18T08:00:00+05:30",
          arrival_time: "2026-12-19T07:05:00+05:30",
          total_duration_min: 1385,
          transfer_count: 1,
          legs: [
            {
              train_number: "12303",
              train_name: "Poorva Express",
              series_key: "12303#2026-12-18",
              origin_station: "HWH",
              origin_name: "Howrah",
              destination_station: "ALJN",
              destination_name: "Aligarh",
              origin_travel_date: "2026-12-18",
              scheduled_departure: "2026-12-18T08:00:00+05:30",
              scheduled_arrival: "2026-12-19T03:00:00+05:30",
              duration_min: 1140,
              origin_stop_seq: 1,
              destination_stop_seq: 10,
              distance_km: 1300,
            },
            {
              train_number: "12225",
              train_name: "Kaifiyat Express",
              series_key: "12225#2026-12-18",
              origin_station: "ALJN",
              origin_name: "Aligarh",
              destination_station: "DLI",
              destination_name: "Delhi",
              origin_travel_date: "2026-12-18",
              scheduled_departure: "2026-12-19T04:00:00+05:30",
              scheduled_arrival: "2026-12-19T07:05:00+05:30",
              duration_min: 185,
              origin_stop_seq: 8,
              destination_stop_seq: 12,
              distance_km: 130,
            },
          ],
          transfers: [
            {
              transfer_id: "xfer-tie-red",
              station_code: "ALJN",
              station_name: "Aligarh",
              arriving_train: "12303",
              departing_train: "12225",
              scheduled_arrival: "2026-12-19T03:00:00+05:30",
              scheduled_departure: "2026-12-19T04:00:00+05:30",
              transfer_duration_min: 60,
              transfer_type: "different_platform",
              buffer_profile: { min: 15, typical: 25, max: 35 },
              slack_above_min_min: 45,
              buffer_reliability: "comfortable",
            },
          ],
          min_buffer_slack_min: 45,
          buffer_reliability: "comfortable",
          ranking_score: 0,
          monitoring_eligible: true,
          monitoring_reason: "Eligible for two-leg monitoring via POST /api/trips.",
          handoff_payload: null,
        },
        {
          candidate_id: "cand-tie-green",
          rank: 2,
          travel_date: "2026-12-18",
          origin_station: "HWH",
          destination_station: "DLI",
          departure_time: "2026-12-18T08:15:00+05:30",
          arrival_time: "2026-12-19T07:05:00+05:30",
          total_duration_min: 1370,
          transfer_count: 1,
          legs: [
            {
              train_number: "12381",
              train_name: "Poorva Two",
              series_key: "12381#2026-12-18",
              origin_station: "HWH",
              origin_name: "Howrah",
              destination_station: "ALJN",
              destination_name: "Aligarh",
              origin_travel_date: "2026-12-18",
              scheduled_departure: "2026-12-18T08:15:00+05:30",
              scheduled_arrival: "2026-12-19T03:00:00+05:30",
              duration_min: 1125,
              origin_stop_seq: 1,
              destination_stop_seq: 10,
              distance_km: 1300,
            },
            {
              train_number: "12225",
              train_name: "Kaifiyat Express",
              series_key: "12225#2026-12-18",
              origin_station: "ALJN",
              origin_name: "Aligarh",
              destination_station: "DLI",
              destination_name: "Delhi",
              origin_travel_date: "2026-12-18",
              scheduled_departure: "2026-12-19T04:00:00+05:30",
              scheduled_arrival: "2026-12-19T07:05:00+05:30",
              duration_min: 185,
              origin_stop_seq: 8,
              destination_stop_seq: 12,
              distance_km: 130,
            },
          ],
          transfers: [
            {
              transfer_id: "xfer-tie-green",
              station_code: "ALJN",
              station_name: "Aligarh",
              arriving_train: "12381",
              departing_train: "12225",
              scheduled_arrival: "2026-12-19T03:00:00+05:30",
              scheduled_departure: "2026-12-19T04:00:00+05:30",
              transfer_duration_min: 60,
              transfer_type: "different_platform",
              buffer_profile: { min: 15, typical: 25, max: 35 },
              slack_above_min_min: 45,
              buffer_reliability: "comfortable",
            },
          ],
          min_buffer_slack_min: 45,
          buffer_reliability: "comfortable",
          ranking_score: 0,
          monitoring_eligible: true,
          monitoring_reason: "Eligible for two-leg monitoring via POST /api/trips.",
          handoff_payload: null,
        },
      ],
    };

    let returnEmpty = false;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith("/api/health")) {
          return new Response(JSON.stringify(HEALTH_OK), { status: 200 });
        }
        if (url.endsWith("/api/journeys/plan") && init?.method === "POST") {
          if (returnEmpty) {
            return new Response(
              JSON.stringify({
                ...tiedPlan,
                count: 0,
                candidates: [],
                message: "No feasible journeys found from HWH to MTC.",
              }),
              { status: 200 },
            );
          }
          return new Response(JSON.stringify(tiedPlan), { status: 200 });
        }
        if (url.endsWith("/api/risk") && init?.method === "POST") {
          const parsed = JSON.parse(String(init.body || "{}")) as {
            transfer: { transfer_id: string };
          };
          const isRed = parsed.transfer.transfer_id === "xfer-tie-red";
          return new Response(
            JSON.stringify({
              risk: {
                transfer_id: parsed.transfer.transfer_id,
                data_age_min: null,
                staleness_state: "silent",
                slack_typ_min: 20,
                slack_pess_min: 5,
                p_miss_typ: isRed ? 0.45 : 0.05,
                p_miss_pess: isRed ? 0.72 : 0.12,
                sample_count_n: 20,
                quantiles: {},
                fallback_level: "train_pair",
                risk_label: isRed ? "RED" : "GREEN",
                reasons: ["Test tie-break"],
                assumptions: {},
                scenario_applied: false,
                is_simulated: false,
                data_timestamp: null,
                confidence: { label: "strong", text: "Based on 20 past runs." },
              },
              inputs: {
                what_if_delay_min: 0,
                now: "2026-12-18T12:00:00+05:30",
                status_source: "none",
                buffer_profile: { min: 15, typical: 25, max: 35 },
              },
            }),
            { status: 200 },
          );
        }
        return new Response("{}", { status: 404 });
      }),
    );

    render(<App />);
    await screen.findByText(/3892 trains ready/i);
    fireEvent.click(screen.getByRole("tab", { name: /Mode B: Find Trains/i }));
    fireEvent.click(screen.getByRole("button", { name: /Find Routes/i }));

    expect(await screen.findByText(/Journey Risk: GREEN/i)).toBeInTheDocument();
    expect(await screen.findByText(/Journey Risk: RED/i)).toBeInTheDocument();
    expect(
      screen.getByText(/Assumptions: daily timetable without running-day masks/i),
    ).toBeInTheDocument();

    // Risk tie-breaker orders GREEN candidate (12381) before RED candidate (12303)
    const cards = Array.from(document.querySelectorAll(".candidate-card")).map(
      (el) => el.textContent || "",
    );
    expect(cards[0]).toContain("12381");
    expect(cards[1]).toContain("12303");

    // No-route state renders honest empty banner
    returnEmpty = true;
    fireEvent.click(screen.getByRole("button", { name: /Find Routes/i }));
    const emptyMatches = await screen.findAllByText(/No feasible journeys found from HWH to MTC\./i);
    expect(emptyMatches.length).toBeGreaterThanOrEqual(1);
  });
});
