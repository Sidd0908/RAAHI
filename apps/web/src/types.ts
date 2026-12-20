export type TransferType = "same_platform" | "different_platform" | "big_junction" | "custom";

export type SimulatorMode = "normal" | "patchy" | "blackout" | "jump";

export interface BufferProfile {
  min: number;
  typical: number;
  max: number;
}

export interface StationSearchItem {
  station_code: string;
  station_name: string;
  alternate_names: string[];
  zone: string | null;
  train_count: number;
  ambiguous_name: boolean;
}

export interface TimetableQuality {
  total_trains: number;
  safe_trains: number;
  broken_trains: number;
  placeholder_trains: number;
  warning_trains: number;
  warnings: string[];
}

export interface HealthResponse {
  status: "ok" | "degraded";
  service: string;
  time: string;
  timetable: {
    available: boolean;
    source: string;
    train_count: number;
    station_count: number;
    quality?: TimetableQuality;
  };
  intelligence: {
    compiled_distributions_available: boolean;
    compiled_dir: string | null;
  };
  storage_mode?: string;
  active_trips: number;
}

export interface LegItinerary {
  train_number: string;
  train_name: string;
  series_key: string;
  origin_station: string;
  origin_name: string;
  destination_station: string;
  destination_name: string;
  origin_travel_date: string;
  scheduled_departure: string;
  scheduled_arrival: string;
  duration_min: number;
  origin_stop_seq: number;
  destination_stop_seq: number;
  distance_km: number;
}

export interface TransferDetails {
  transfer_id: string;
  station_code: string;
  station_name: string;
  arriving_train: string;
  departing_train: string;
  scheduled_arrival: string;
  scheduled_departure: string;
  transfer_duration_min: number;
  transfer_type: string;
  buffer_profile: BufferProfile;
}

export interface StatusEvent {
  series_key: string;
  delay_min: number;
  last_station: string;
  reported_at: string;
  received_at: string;
  source: "live" | "simulated" | "static";
}

export interface RiskConfidence {
  label: string;
  text: string;
}

export type RiskLabel = "GREEN" | "YELLOW" | "ORANGE" | "RED";

export interface RiskAssessment {
  transfer_id: string;
  data_age_min: number | null;
  staleness_state: "fresh" | "aging" | "stale" | "silent";
  slack_typ_min: number | null;
  slack_pess_min: number | null;
  p_miss_typ: number | null;
  p_miss_pess: number | null;
  sample_count_n: number | null;
  quantiles: Record<string, Record<string, number>>;
  fallback_level: string | null;
  risk_label: RiskLabel;
  reasons: string[];
  assumptions: Record<string, unknown>;
  scenario_applied: boolean;
  is_simulated: boolean;
  data_timestamp: string | null;
  confidence?: RiskConfidence | null;
}

export interface NextServiceOption {
  train_number: string;
  train_name: string;
  departure_station: string;
  arrival_station: string;
  arrival_station_name: string;
  departure: string;
  arrival: string;
  duration_min: number;
  wait_min: number;
  same_times_as?: string[];
}

export interface AlertNextService {
  train_number: string;
  train_name?: string;
  departure: string;
  arrival: string;
  same_times_as?: string[];
}

export interface AlertRecord {
  trip_id?: string;
  sent_at: string;
  level: string;
  kind?: string;
  subject?: string;
  message: string;
  reason?: string;
  next_services?: AlertNextService[];
  decision_deadline?: string | null;
  p_miss_typ?: number;
  p_miss_pess?: number;
  data_age_min?: number;
  delivery_status?: string;
  message_id?: string;
  error?: string;
  dedupe_key?: string;
  is_simulated?: boolean;
}

export interface AlertHistoryResponse {
  trip_id: string;
  count: number;
  alerts: AlertRecord[];
  integration_status?: string;
  message?: string;
  source?: string;
}

export interface AlertDecisionSummary {
  trip_id: string;
  level: string;
  send: boolean;
  kind: string | null;
  reason: string;
  subject: string;
  message: string;
  decision_deadline: string | null;
  dedupe_key: string;
  is_simulated: boolean;
}

export interface DisruptionEventRecord {
  trip_id: string;
  series_key: string;
  mode: string;
  injected_delay_min: number;
  occurred_at: string;
  source: string;
  detail_type: string;
}

export interface TripResponse {
  trip_id: string;
  created_at: string;
  email: string | null;
  evaluated_at: string;
  itinerary: {
    travel_date: string;
    leg_a: LegItinerary;
    leg_b: LegItinerary;
    transfer: TransferDetails;
    total_duration_min: number;
  };
  latest_status: StatusEvent | null;
  data_age_min: number | null;
  expected_arrival: string;
  risk_status: "available" | "unavailable" | "error";
  risk_unavailable_reason: string | null;
  risk_assessment: RiskAssessment | null;
  evaluation_error?: string | null;
  latest_decision?: AlertDecisionSummary | null;
  timetable_warnings?: string[];
  next_services: NextServiceOption[];
  next_services_message: string;
  recovery_candidates?: AlertNextService[];
  decision_deadline: string | null;
  decision_deadline_assumption: string;
  simulator: {
    mode: SimulatorMode;
    last_station: string;
    latest_delay_min: number;
    latest_reported_at: string | null;
    tick_count: number;
    emitted_count: number;
    latest_event: StatusEvent | null;
    storage_mode?: string;
    status_events?: StatusEvent[];
    disruption_events: DisruptionEventRecord[];
  };
  evaluation_meta: {
    evaluation_count: number;
    last_evaluated_at: string | null;
    last_evaluation_trigger: string | null;
    assessed_at?: string | null;
    evaluation_error?: string | null;
  };
  alerts: AlertRecord[];
}

export interface SimulateResponse {
  simulation: {
    mode: SimulatorMode;
    emitted: boolean;
    status_event: StatusEvent | null;
    disruption_event: DisruptionEventRecord | null;
    data_age_min: number | null;
    note: string;
  };
  trip: TripResponse;
}

export interface CreateTripPayload {
  train_a: string;
  origin_station: string;
  transfer_station: string;
  train_b: string;
  destination_station: string;
  travel_date: string;
  email?: string;
  transfer_type: string;
  custom_buffer?: BufferProfile;
  allow_next_day_transfer?: boolean;
  b_departure_date?: string;
}

export interface RiskApiTransferInput {
  transfer_id?: string;
  station_code: string;
  arriving_train: string;
  departing_train: string;
  scheduled_arrival: string;
  scheduled_departure: string;
  transfer_type?: string;
  buffer_profile?: BufferProfile;
}

export interface RiskApiStatusInput {
  delay_min: number;
  last_station: string;
  reported_at: string;
  source: "live" | "simulated" | "static";
  travel_date?: string;
}

export interface RiskApiRequest {
  transfer: RiskApiTransferInput;
  status?: RiskApiStatusInput | null;
  now?: string;
  what_if_delay_min?: number;
}

export interface RiskApiResponse {
  risk: RiskAssessment;
  inputs: {
    what_if_delay_min: number;
    now: string;
    status_source: string;
    buffer_profile: BufferProfile;
  };
}

export type BufferReliability = "direct" | "comfortable" | "moderate" | "tight";

export interface PlannedLeg {
  train_number: string;
  train_name: string;
  series_key: string;
  origin_station: string;
  origin_name: string;
  destination_station: string;
  destination_name: string;
  origin_travel_date: string;
  scheduled_departure: string;
  scheduled_arrival: string;
  duration_min: number;
  origin_stop_seq: number;
  destination_stop_seq: number;
  distance_km: number;
}

export interface PlannedTransfer {
  transfer_id: string;
  station_code: string;
  station_name: string;
  arriving_train: string;
  departing_train: string;
  scheduled_arrival: string;
  scheduled_departure: string;
  transfer_duration_min: number;
  transfer_type: string;
  buffer_profile: BufferProfile;
  slack_above_min_min: number;
  buffer_reliability: Exclude<BufferReliability, "direct">;
}

export interface PlannedJourneyCandidate {
  candidate_id: string;
  rank: number;
  travel_date: string;
  origin_station: string;
  destination_station: string;
  departure_time: string;
  arrival_time: string;
  total_duration_min: number;
  transfer_count: number;
  legs: PlannedLeg[];
  transfers: PlannedTransfer[];
  min_buffer_slack_min: number | null;
  buffer_reliability: BufferReliability;
  ranking_score: number;
  monitoring_eligible: boolean;
  monitoring_reason: string;
  handoff_payload: CreateTripPayload | null;
}

export interface PlanJourneysPayload {
  origin_station: string;
  destination_station: string;
  travel_date: string;
  departure_after?: string;
  max_transfers?: number;
  transfer_type?: string;
  custom_buffer?: BufferProfile;
  max_results?: number;
}

export interface PlanJourneysResponse {
  origin_station: string;
  origin_name: string;
  destination_station: string;
  destination_name: string;
  travel_date: string;
  departure_after: string;
  max_transfers: number;
  transfer_type: string;
  buffer_profile: BufferProfile;
  count: number;
  candidates: PlannedJourneyCandidate[];
  message: string;
}
