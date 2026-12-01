"""Multi-window availability and latency SLO burn-rate evaluation."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from fractions import Fraction

from app.detection.contracts import (
	AlgorithmIdentity,
	DataQuality,
	DEFAULT_ALGORITHM,
	DEFAULT_RULE,
	DetectionDecision,
	DetectionStatus,
	NamedValue,
	ReasonCode,
	RuleIdentity,
	Severity,
	WindowBounds,
	utc_datetime,
)


@dataclass(frozen=True, slots=True)
class WindowStats:
	total: int
	bad: int
	coverage: Fraction
	valid: bool = True
	bounds: WindowBounds | None = None
	reason_codes: tuple[ReasonCode, ...] = ()

	def __post_init__(self) -> None:
		if type(self.total) is not int or type(self.bad) is not int:
			raise ValueError("request counts must be integers")
		if self.total < 0 or self.bad < 0:
			raise ValueError("request counts cannot be negative")
		if isinstance(self.coverage, (int, float)) and not isinstance(
			self.coverage, bool
		):
			object.__setattr__(self, "coverage", Fraction(str(self.coverage)))
		if not 0 <= self.bad <= self.total:
			raise ValueError("bad requests must be between zero and total")
		if not 0 <= self.coverage <= 1:
			raise ValueError("coverage must be between zero and one")
		object.__setattr__(
			self,
			"reason_codes",
			tuple(dict.fromkeys(self.reason_codes)),
		)


@dataclass(frozen=True, slots=True)
class BurnRateTier:
	severity: Severity
	long_window: timedelta
	short_window: timedelta
	threshold: Fraction

	def __post_init__(self) -> None:
		if self.long_window <= self.short_window or self.short_window <= timedelta(0):
			raise ValueError("burn-rate windows must be positive and ordered")
		if self.threshold <= 0:
			raise ValueError("burn-rate threshold must be positive")
		if not isinstance(self.threshold, Fraction):
			raise TypeError("burn-rate threshold must use exact Fraction arithmetic")


DEFAULT_BURN_RATE_TIERS = (
	BurnRateTier(
		Severity.CRITICAL,
		timedelta(hours=1),
		timedelta(minutes=5),
		Fraction(144, 10),
	),
	BurnRateTier(
		Severity.HIGH,
		timedelta(hours=6),
		timedelta(minutes=30),
		Fraction(6),
	),
	BurnRateTier(
		Severity.MEDIUM,
		timedelta(hours=24),
		timedelta(hours=2),
		Fraction(3),
	),
	BurnRateTier(
		Severity.LOW,
		timedelta(hours=72),
		timedelta(hours=6),
		Fraction(1),
	),
)


@dataclass(frozen=True, slots=True)
class BurnRateConfig:
	slo_target: Fraction = Fraction(999, 1000)
	minimum_requests: int = 1
	minimum_coverage: Fraction = Fraction(4, 5)
	tiers: tuple[BurnRateTier, ...] = DEFAULT_BURN_RATE_TIERS

	def __post_init__(self) -> None:
		object.__setattr__(self, "tiers", tuple(self.tiers))
		if not 0 < self.slo_target < 1:
			raise ValueError("SLO target must be between zero and one")
		if self.minimum_requests < 1:
			raise ValueError("minimum requests must be positive")
		if not 0 <= self.minimum_coverage <= 1:
			raise ValueError("minimum coverage must be between zero and one")
		if not isinstance(self.slo_target, Fraction):
			raise TypeError("SLO target must use exact Fraction arithmetic")
		if not isinstance(self.minimum_coverage, Fraction):
			raise TypeError("minimum coverage must use exact Fraction arithmetic")
		severities = [tier.severity for tier in self.tiers]
		if not severities:
			raise ValueError("at least one burn-rate tier is required")
		if len(severities) != len(set(severities)):
			raise ValueError("burn-rate tiers must have unique severities")


@dataclass(frozen=True, slots=True)
class BurnRatePair:
	severity: Severity
	long_stats: WindowStats | None
	short_stats: WindowStats | None


@dataclass(frozen=True, slots=True)
class TierBurnRateResult:
	severity: Severity
	long_burn_rate: Fraction | None
	short_burn_rate: Fraction | None
	status: DetectionStatus
	reason_codes: tuple[ReasonCode, ...]


@dataclass(frozen=True, slots=True)
class BurnRateResult:
	decision: DetectionDecision
	tiers: tuple[TierBurnRateResult, ...]


def _burn_rate(stats: WindowStats, slo_target: Fraction) -> Fraction | None:
	if stats.total == 0:
		return None
	return Fraction(stats.bad, stats.total) / (1 - slo_target)


def _window_reasons(
	stats: WindowStats | None,
	config: BurnRateConfig,
) -> tuple[ReasonCode, ...]:
	if stats is None:
		return (ReasonCode.MISSING_DATA,)
	reasons = list(stats.reason_codes)
	if not stats.valid:
		reasons.append(ReasonCode.INVALID_DATA)
	if stats.total == 0:
		reasons.append(ReasonCode.ZERO_TRAFFIC)
	elif stats.total < config.minimum_requests:
		reasons.append(ReasonCode.INSUFFICIENT_MINIMUM)
	if stats.coverage < config.minimum_coverage:
		reasons.append(ReasonCode.INSUFFICIENT_COVERAGE)
	return tuple(dict.fromkeys(reasons))


def evaluate_burn_rate(
	pairs: tuple[BurnRatePair, ...],
	evaluated_at: datetime,
	watermark: datetime,
	*,
	config: BurnRateConfig = BurnRateConfig(),
	rule: RuleIdentity = DEFAULT_RULE,
	algorithm: AlgorithmIdentity = DEFAULT_ALGORITHM,
) -> BurnRateResult:
	evaluation = utc_datetime(evaluated_at)
	watermark_time = utc_datetime(watermark)
	pair_severities = [pair.severity for pair in pairs]
	if len(pair_severities) != len(set(pair_severities)):
		raise ValueError("burn-rate input pairs must have unique severities")
	if set(pair_severities) - {tier.severity for tier in config.tiers}:
		raise ValueError("burn-rate inputs contain an unconfigured severity")
	pair_by_severity = {pair.severity: pair for pair in pairs}
	tier_results: list[TierBurnRateResult] = []
	all_windows: list[WindowBounds] = []
	threshold_values: list[NamedValue] = [
		NamedValue("slo_target", config.slo_target),
		NamedValue("error_budget", 1 - config.slo_target),
	]
	observed_values: list[NamedValue] = []

	for tier in config.tiers:
		pair = pair_by_severity.get(tier.severity)
		if pair is None:
			long_stats = short_stats = None
		else:
			long_stats = pair.long_stats
			short_stats = pair.short_stats
		for stats, expected_duration in (
			(long_stats, tier.long_window),
			(short_stats, tier.short_window),
		):
			if stats is not None and stats.bounds is not None:
				if stats.bounds.end > watermark_time:
					raise ValueError("SLO window cannot extend past its watermark")
				if stats.bounds.end - stats.bounds.start != expected_duration:
					raise ValueError(
						"window bounds do not match the configured burn-rate tier"
					)
				all_windows.append(stats.bounds)
		long_reasons = _window_reasons(long_stats, config)
		short_reasons = _window_reasons(short_stats, config)
		reasons = tuple(dict.fromkeys((*long_reasons, *short_reasons)))
		long_rate = (
			_burn_rate(long_stats, config.slo_target)
			if long_stats is not None
			else None
		)
		short_rate = (
			_burn_rate(short_stats, config.slo_target)
			if short_stats is not None
			else None
		)
		unknown = bool(reasons)
		firing = (
			not unknown
			and long_rate is not None
			and short_rate is not None
			and long_rate >= tier.threshold
			and short_rate >= tier.threshold
		)
		tier_status = (
			DetectionStatus.UNKNOWN
			if unknown
			else DetectionStatus.FIRING
			if firing
			else DetectionStatus.HEALTHY
		)
		tier_reasons = (
			(ReasonCode.THRESHOLD_MET,)
			if firing
			else reasons
			if unknown
			else (ReasonCode.THRESHOLD_NOT_MET,)
		)
		tier_results.append(
			TierBurnRateResult(
				severity=tier.severity,
				long_burn_rate=long_rate,
				short_burn_rate=short_rate,
				status=tier_status,
				reason_codes=tier_reasons,
			)
		)
		threshold_values.extend(
			(
				NamedValue(f"{tier.severity.value}_threshold", tier.threshold),
				NamedValue(
					f"{tier.severity.value}_long_window_seconds",
					int(tier.long_window.total_seconds()),
				),
				NamedValue(
					f"{tier.severity.value}_short_window_seconds",
					int(tier.short_window.total_seconds()),
				),
			)
		)
		observed_values.extend(
			(
				NamedValue(
					f"{tier.severity.value}_long_burn_rate",
					long_rate,
				),
				NamedValue(
					f"{tier.severity.value}_short_burn_rate",
					short_rate,
				),
			)
		)

	firing_tiers = [
		result
		for result in tier_results
		if result.status == DetectionStatus.FIRING
	]
	unknown_tiers = [
		result
		for result in tier_results
		if result.status == DetectionStatus.UNKNOWN
	]
	if firing_tiers:
		status = DetectionStatus.FIRING
		severity = max(
			(result.severity for result in firing_tiers),
			key=lambda item: item.rank,
		)
		reasons = (ReasonCode.THRESHOLD_MET,)
	elif unknown_tiers:
		status = DetectionStatus.UNKNOWN
		severity = None
		reasons = tuple(
			dict.fromkeys(
				reason
				for result in unknown_tiers
				for reason in result.reason_codes
			)
		)
	else:
		status = DetectionStatus.HEALTHY
		severity = None
		reasons = (ReasonCode.THRESHOLD_NOT_MET,)

	unique_windows = tuple(dict.fromkeys(all_windows))
	coverages = [
		stats.coverage
		for pair in pairs
		for stats in (pair.long_stats, pair.short_stats)
		if stats is not None
	]
	quality = DataQuality(
		coverage=min(coverages, default=Fraction(0)),
		flags=tuple(
			dict.fromkeys(
				reason
				for result in tier_results
				if result.status == DetectionStatus.UNKNOWN
				for reason in result.reason_codes
			)
		),
	)
	return BurnRateResult(
		decision=DetectionDecision(
			rule=rule,
			algorithm=algorithm,
			evaluated_at=evaluation,
			watermark=watermark_time,
			windows=unique_windows,
			status=status,
			severity=severity,
			reason_codes=reasons,
			quality=quality,
			thresholds=tuple(threshold_values),
			observed=tuple(observed_values),
		),
		tiers=tuple(tier_results),
	)


@dataclass(frozen=True, slots=True)
class RequestObservation:
	event_time: datetime
	status_code: int
	health_check: bool = False

	def __post_init__(self) -> None:
		object.__setattr__(self, "event_time", utc_datetime(self.event_time))
		if type(self.status_code) is not int or not 100 <= self.status_code <= 599:
			raise ValueError("HTTP status code must be an integer from 100 to 599")


@dataclass(frozen=True, slots=True)
class RequestEligibility:
	exclude_health_checks: bool = True
	count_client_errors_as_bad: bool = False


def aggregate_request_window(
	observations: tuple[RequestObservation, ...],
	window: WindowBounds,
	*,
	eligibility: RequestEligibility = RequestEligibility(),
	coverage: Fraction = Fraction(1),
) -> WindowStats:
	selected = [
		item
		for item in observations
		if window.contains(item.event_time)
		and not (eligibility.exclude_health_checks and item.health_check)
	]
	bad = sum(
		item.status_code >= 500
		or (eligibility.count_client_errors_as_bad and item.status_code >= 400)
		for item in selected
	)
	return WindowStats(
		total=len(selected),
		bad=bad,
		coverage=coverage,
		valid=True,
		bounds=window,
		reason_codes=(
			(ReasonCode.NO_ELIGIBLE_REQUESTS,)
			if not selected
			else ()
		),
	)
