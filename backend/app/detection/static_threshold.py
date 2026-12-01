"""Simple deterministic numeric threshold detector for comparison baselines."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
import math

from app.detection.contracts import (
	AlgorithmIdentity,
	DataQuality,
	DEFAULT_ALGORITHM,
	DetectionDecision,
	DetectionStatus,
	NamedValue,
	ReasonCode,
	RuleIdentity,
	Severity,
	utc_datetime,
)


class Comparison(StrEnum):
	GREATER_THAN = ">"
	GREATER_THAN_OR_EQUAL = ">="
	LESS_THAN = "<"
	LESS_THAN_OR_EQUAL = "<="
	EQUAL = "=="
	NOT_EQUAL = "!="


@dataclass(frozen=True, slots=True)
class ThresholdConfig:
	metric_name: str
	operator: Comparison
	threshold: Decimal
	severity: Severity = Severity.MEDIUM

	def __post_init__(self) -> None:
		if not self.metric_name.strip():
			raise ValueError("metric name is required")
		if not self.threshold.is_finite():
			raise ValueError("threshold must be finite")


@dataclass(frozen=True, slots=True)
class ThresholdObservation:
	metric_name: str
	value: int | float | Decimal
	valid: bool = True

	def __post_init__(self) -> None:
		if not self.metric_name.strip():
			raise ValueError("metric name is required")
		if isinstance(self.value, bool):
			raise ValueError("threshold values cannot be booleans")
		if isinstance(self.value, float) and not math.isfinite(self.value):
			raise ValueError("threshold values must be finite")
		try:
			decimal_value = Decimal(str(self.value))
		except InvalidOperation as error:
			raise ValueError("threshold value is not numeric") from error
		if not decimal_value.is_finite():
			raise ValueError("threshold values must be finite")
		object.__setattr__(self, "value", decimal_value)


def evaluate_static_threshold(
	config: ThresholdConfig,
	observation: ThresholdObservation | None,
	evaluated_at: datetime,
	watermark: datetime,
	*,
	rule: RuleIdentity | None = None,
	algorithm: AlgorithmIdentity | None = None,
) -> DetectionDecision:
	active_rule = rule or RuleIdentity(
		f"static-threshold:{config.metric_name}",
		"1",
	)
	active_algorithm = algorithm or AlgorithmIdentity("static-threshold", "1")
	if observation is None or observation.metric_name != config.metric_name:
		status = DetectionStatus.UNKNOWN
		severity = None
		reasons = (ReasonCode.MISSING_DATA,)
		observed_value: str | None = None
	elif not observation.valid:
		status = DetectionStatus.UNKNOWN
		severity = None
		reasons = (ReasonCode.INVALID_DATA,)
		observed_value = str(observation.value)
	else:
		observed_value = str(observation.value)
		operators = {
			Comparison.GREATER_THAN: observation.value > config.threshold,
			Comparison.GREATER_THAN_OR_EQUAL: observation.value >= config.threshold,
			Comparison.LESS_THAN: observation.value < config.threshold,
			Comparison.LESS_THAN_OR_EQUAL: observation.value <= config.threshold,
			Comparison.EQUAL: observation.value == config.threshold,
			Comparison.NOT_EQUAL: observation.value != config.threshold,
		}
		fires = operators[config.operator]
		status = (
			DetectionStatus.FIRING if fires else DetectionStatus.HEALTHY
		)
		severity = config.severity if fires else None
		reasons = (
			(ReasonCode.THRESHOLD_MET,)
			if fires
			else (ReasonCode.THRESHOLD_NOT_MET,)
		)
	return DetectionDecision(
		rule=active_rule,
		algorithm=active_algorithm,
		evaluated_at=utc_datetime(evaluated_at),
		watermark=utc_datetime(watermark),
		windows=(),
		status=status,
		severity=severity,
		reason_codes=reasons,
		quality=DataQuality(
			coverage=1 if observation is not None and observation.valid else 0,
			flags=reasons if status == DetectionStatus.UNKNOWN else (),
		),
		thresholds=(
			NamedValue("metric_name", config.metric_name),
			NamedValue("operator", config.operator.value),
			NamedValue("threshold", config.threshold),
		),
		observed=(
			NamedValue("value", observed_value),
		),
	)
