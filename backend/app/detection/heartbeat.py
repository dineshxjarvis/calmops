"""Immutable periodic-heartbeat absence and recovery state transitions."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from app.detection.contracts import (
	AlgorithmIdentity,
	DataQuality,
	DetectionDecision,
	DetectionStatus,
	NamedValue,
	ReasonCode,
	RuleIdentity,
	Severity,
	WindowBounds,
	utc_datetime,
)
from app.detection.windows import (
	DEFAULT_EVALUATION_INTERVAL,
	DEFAULT_WATERMARK_DELAY,
	build_window_plan,
)


class PipelineHealth(StrEnum):
	HEALTHY = "healthy"
	DEGRADED = "degraded"
	UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class HeartbeatObservation:
	observation_id: str
	event_time: datetime

	def __post_init__(self) -> None:
		if not self.observation_id.strip() or len(self.observation_id) > 128:
			raise ValueError("heartbeat observation ID is required")
		object.__setattr__(self, "event_time", utc_datetime(self.event_time))


@dataclass(frozen=True, slots=True)
class HeartbeatConfig:
	configured_at: datetime
	expected_interval: timedelta = timedelta(seconds=30)
	recovery_interval_tolerance: timedelta = timedelta(seconds=5)
	absence_threshold: timedelta = timedelta(seconds=120)
	consecutive_absence_evaluations: int = 2
	recovery_observations: int = 3
	startup_grace: timedelta = timedelta(seconds=120)
	enabled: bool = True
	configured: bool = True
	suppress_when_degraded: bool = True
	severity: Severity = Severity.HIGH

	def __post_init__(self) -> None:
		object.__setattr__(self, "configured_at", utc_datetime(self.configured_at))
		if self.expected_interval <= timedelta(0):
			raise ValueError("expected heartbeat interval must be positive")
		if (
			self.recovery_interval_tolerance < timedelta(0)
			or self.recovery_interval_tolerance >= self.expected_interval
		):
			raise ValueError(
				"recovery interval tolerance must be non-negative and shorter "
				"than the expected interval"
			)
		if self.absence_threshold <= timedelta(0):
			raise ValueError("absence threshold must be positive")
		if self.consecutive_absence_evaluations < 1:
			raise ValueError("absence evaluation count must be positive")
		if self.recovery_observations < 1:
			raise ValueError("recovery observation count must be positive")
		if self.startup_grace < timedelta(0):
			raise ValueError("startup grace cannot be negative")


@dataclass(frozen=True, slots=True)
class HeartbeatState:
	last_heartbeat_time: datetime | None = None
	absence_evaluations: int = 0
	recovery_observation_count: int = 0
	last_evaluation_window: WindowBounds | None = None
	last_recovery_observation_time: datetime | None = None
	last_recovery_observation_id: str | None = None
	firing: bool = False

	def __post_init__(self) -> None:
		for name in (
			"last_heartbeat_time",
			"last_recovery_observation_time",
		):
			value = getattr(self, name)
			if value is not None:
				object.__setattr__(self, name, utc_datetime(value))
		if self.absence_evaluations < 0 or self.recovery_observation_count < 0:
			raise ValueError("heartbeat state counters cannot be negative")
		if self.firing and self.last_recovery_observation_time is None:
			raise ValueError("firing heartbeat state requires a recovery cursor")
		if (
			self.last_recovery_observation_id is not None
			and self.last_recovery_observation_time is None
		):
			raise ValueError("recovery observation ID requires its timestamp")


@dataclass(frozen=True, slots=True)
class HeartbeatResult:
	decision: DetectionDecision
	state: HeartbeatState


def evaluate_heartbeat(
	config: HeartbeatConfig,
	state: HeartbeatState,
	observations: tuple[HeartbeatObservation, ...],
	evaluated_at: datetime,
	pipeline_health: PipelineHealth,
	*,
	watermark_delay: timedelta = DEFAULT_WATERMARK_DELAY,
	evaluation_interval: timedelta = DEFAULT_EVALUATION_INTERVAL,
	rule: RuleIdentity | None = None,
	algorithm: AlgorithmIdentity | None = None,
) -> HeartbeatResult:
	evaluation = utc_datetime(evaluated_at)
	plan = build_window_plan(
		evaluation,
		evaluation_interval,
		watermark_delay=watermark_delay,
		evaluation_interval=evaluation_interval,
	)
	active_rule = rule or RuleIdentity("heartbeat-absence", "1")
	active_algorithm = algorithm or AlgorithmIdentity("heartbeat-state-machine", "1")
	reasons: list[ReasonCode] = []
	new_state = state
	status: DetectionStatus
	severity: Severity | None = None

	if not config.configured:
		status = DetectionStatus.SUPPRESSED
		reasons.append(ReasonCode.NOT_CONFIGURED)
	elif not config.enabled:
		status = DetectionStatus.SUPPRESSED
		reasons.append(ReasonCode.DISABLED)
	elif (
		config.suppress_when_degraded
		and pipeline_health != PipelineHealth.HEALTHY
	):
		status = DetectionStatus.SUPPRESSED
		reasons.append(
			ReasonCode.TELEMETRY_UNAVAILABLE
			if pipeline_health == PipelineHealth.UNAVAILABLE
			else ReasonCode.PIPELINE_DEGRADED
		)
	elif plan.watermark < config.configured_at + config.startup_grace:
		status = DetectionStatus.SUPPRESSED
		reasons.append(ReasonCode.STARTUP_GRACE)
	elif (
		state.last_evaluation_window is not None
		and plan.window.start < state.last_evaluation_window.start
	):
		status = DetectionStatus.SUPPRESSED
		reasons.append(ReasonCode.STALE_EVALUATION)
	else:
		eligible_by_id: dict[str, HeartbeatObservation] = {}
		for item in observations:
			if (
				item.event_time > plan.watermark
				or item.event_time < config.configured_at
			):
				continue
			prior = eligible_by_id.get(item.observation_id)
			if prior is not None and prior != item:
				raise ValueError(
					"one heartbeat observation ID cannot have multiple timestamps"
				)
			eligible_by_id[item.observation_id] = item
		eligible = tuple(
			sorted(
				eligible_by_id.values(),
				key=lambda item: (item.event_time, item.observation_id),
			)
		)
		latest = max(
			eligible,
			key=lambda item: (item.event_time, item.observation_id),
			default=None,
		)
		last_heartbeat = state.last_heartbeat_time
		if latest is not None and (
			last_heartbeat is None or latest.event_time > last_heartbeat
		):
			last_heartbeat = latest.event_time
		reference_time = last_heartbeat or config.configured_at
		absent = plan.watermark - reference_time >= config.absence_threshold
		absence_count = state.absence_evaluations
		recovery_count = state.recovery_observation_count if state.firing else 0
		recovery_time = state.last_recovery_observation_time
		recovery_id = state.last_recovery_observation_id
		firing = state.firing
		is_new_window = (
			state.last_evaluation_window is None
			or plan.window.start > state.last_evaluation_window.start
		)
		is_consecutive_window = (
			state.last_evaluation_window is None
			or plan.window.start == state.last_evaluation_window.end
		)
		if is_new_window and not is_consecutive_window:
			absence_count = 0
		if firing:
			if absent:
				recovery_count = 0
				status = DetectionStatus.FIRING
				severity = config.severity
				reasons.append(ReasonCode.HEARTBEAT_ABSENT)
			else:
				minimum_spacing = (
					config.expected_interval
					- config.recovery_interval_tolerance
				)
				maximum_spacing = (
					config.expected_interval
					+ config.recovery_interval_tolerance
				)
				new_recovery = sorted(
					(
						item
						for item in eligible
						if recovery_time is None
						or item.event_time > recovery_time
					),
					key=lambda item: (item.event_time, item.observation_id),
				)
				for item in new_recovery:
					if item.observation_id == recovery_id:
						continue
					spacing = (
						item.event_time - recovery_time
						if recovery_time is not None
						else None
					)
					if spacing is not None and spacing < minimum_spacing:
						continue
					if spacing is not None and spacing > maximum_spacing:
						recovery_count = 1
					else:
						recovery_count += 1
					recovery_time = item.event_time
					recovery_id = item.observation_id
			if (
				not absent
				and recovery_count >= config.recovery_observations
			):
				firing = False
				absence_count = 0
				recovery_count = 0
				status = DetectionStatus.HEALTHY
				reasons.append(ReasonCode.THRESHOLD_NOT_MET)
			elif not absent:
				status = DetectionStatus.FIRING
				severity = config.severity
				reasons.append(ReasonCode.INSUFFICIENT_RECOVERY)
		elif not absent:
			firing = False
			absence_count = 0
			recovery_count = 0
			status = DetectionStatus.HEALTHY
			reasons.append(ReasonCode.THRESHOLD_NOT_MET)
		else:
			if is_new_window:
				absence_count += 1
			if absence_count >= config.consecutive_absence_evaluations:
				firing = True
				status = DetectionStatus.FIRING
				severity = config.severity
				recovery_count = 0
				recovery_time = plan.watermark
				recovery_id = None
				reasons.append(ReasonCode.HEARTBEAT_ABSENT)
			else:
				status = DetectionStatus.UNKNOWN
				reasons.append(ReasonCode.MISSING_DATA)
		new_state = HeartbeatState(
			last_heartbeat_time=last_heartbeat,
			absence_evaluations=absence_count,
			recovery_observation_count=recovery_count,
			last_evaluation_window=(
				plan.window if is_new_window else state.last_evaluation_window
			),
			last_recovery_observation_time=recovery_time,
			last_recovery_observation_id=recovery_id,
			firing=firing,
		)

	decision = DetectionDecision(
		rule=active_rule,
		algorithm=active_algorithm,
		evaluated_at=evaluation,
		watermark=plan.watermark,
		windows=(plan.window,),
		status=status,
		severity=severity,
		reason_codes=tuple(reasons),
		quality=DataQuality(
			coverage=1 if pipeline_health == PipelineHealth.HEALTHY else 0,
			flags=tuple(reasons),
		),
		thresholds=(
			NamedValue(
				"expected_interval_seconds",
				int(config.expected_interval.total_seconds()),
			),
			NamedValue(
				"recovery_interval_tolerance_seconds",
				int(config.recovery_interval_tolerance.total_seconds()),
			),
			NamedValue(
				"absence_threshold_seconds",
				int(config.absence_threshold.total_seconds()),
			),
			NamedValue(
				"consecutive_absence_evaluations",
				config.consecutive_absence_evaluations,
			),
			NamedValue("recovery_observations", config.recovery_observations),
		),
		observed=(
			NamedValue("absence_evaluations", new_state.absence_evaluations),
			NamedValue(
				"recovery_observation_count",
				new_state.recovery_observation_count,
			),
			NamedValue("last_heartbeat_time", (
				new_state.last_heartbeat_time.isoformat()
				if new_state.last_heartbeat_time
				else None
			)),
		),
	)
	return HeartbeatResult(decision, new_state)
