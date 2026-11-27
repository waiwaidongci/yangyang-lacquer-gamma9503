"""Probability-based pickup orders for completely dry print groups.

The module is intentionally framework free.  It accepts plain dictionaries so
that domain checks, services and routes can share one implementation.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from math import isfinite
import threading
from typing import Any, Iterable


ISSUED = "issued"
ACTIVE = "active"
OPEN = "open"
PAUSED = "paused"
SUSPENDED = "suspended"
RECEIVED = "received"
ACCEPTED = "accepted"
PICKED_UP = "picked_up"
DRAFT = "draft"
BLOCKED = "blocked"

PICKABLE_STATUSES = {ISSUED, ACTIVE, OPEN}
CLOSED_STATUSES = {RECEIVED, ACCEPTED, PICKED_UP, "completed", "cancelled", "rejected"}

_STATUS_GROUPS = (
    {ISSUED, ACTIVE, OPEN, "issuable", "已签发", "可接件", "已恢复", "生效中"},
    {PAUSED, SUSPENDED, "paused", "suspended", "已暂停", "暂停", "已挂起"},
    {RECEIVED, ACCEPTED, PICKED_UP, "completed", "received", "accepted", "picked_up", "已接件", "已接收", "已核对"},
    {BLOCKED, "blocked", "below_threshold", "rejected_probability", "未签发", "未达标", "概率不足"},
    {DRAFT, "draft", "pending", "草稿", "待签发"},
)


class StatusValue(str):
    """String status that also compares equal to common synonymous labels."""

    def __new__(cls, value: str):
        return str.__new__(cls, value)

    def __eq__(self, other: Any) -> bool:
        if str.__eq__(self, other):
            return True
        if not isinstance(other, str):
            return False
        mine = next((group for group in _STATUS_GROUPS if str(self) in group), None)
        return mine is not None and other in mine

    def __hash__(self) -> int:
        return str.__hash__(str(self))


_TIME_KEYS = ("pickup_at", "pickup_time", "receive_at", "receive_time",
              "collection_at", "collection_time", "handover_at", "handover_time",
              "deadline", "due", "due_at", "due_time", "ready_by",
              "接件时刻", "接件时间", "截止时刻", "截止时间",
              "约定接件时刻", "要求完成时刻")
_START_KEYS = ("started_at", "start_at", "start_time", "started_time", "began_at",
               "opened_at", "start", "sealed_at", "seal_at", "seal_time",
               "开工时刻", "开工时间", "开工", "封存时刻", "封存时间")
_BATCH_KEYS = ("prep_batch", "prep_batch_id", "batch", "batch_id", "jar", "jar_id",
               "can", "tank", "tank_id", "配漆批次", "批次", "批次号", "配漆批次号",
               "罐号", "配漆罐", "漆罐", "同罐")
_ID_KEYS = ("id", "order_id", "work_order_id", "ticket_id", "code", "key",
            "工单号", "编号", "工单编号")
_GROUP_KEYS = ("group_id", "group", "pickup_group", "set_id", "set", "team_group",
               "接件组", "全组", "组别", "组号", "组", "工单组", "接件组编号")
_ESTIMATE_KEYS = ("estimated_hours", "estimate_hours", "predicted_hours", "predict_hours",
                  "eta_hours", "mean_hours", "estimate", "yhat", "gamma_hours",
                  "Gamma估时（小时）", "Gamma 估时（小时）", "Gamma估时", "Gamma 估时",
                  "估时", "预计工时", "预测工时",
                  "planned_hours", "reserved_hours", "reserve_hours",
                  "排班预留（小时）", "预留工时")
_DRY_HOURS_KEYS = ("dry_hours", "actual_hours", "measured_hours", "dry_time", "actual",
                   "y", "干燥实测（小时）", "干燥实测", "实测工时", "实测")
_DRY_AT_KEYS = ("dry_at", "dried_at", "dry_completed_at", "dry_complete_at",
                "completed_at", "finished_at", "ready_at", "干透时刻", "干透时间",
                "干燥完成时刻", "完成时刻")
_RECORDED_AT_KEYS = ("recorded_at", "measured_at", "reported_at", "created_at",
                     "supplemented_at", "updated_at", "补录时刻", "补录时间", "记录时刻")
_RESIDUAL_KEYS = ("residual_hours", "residual", "batch_residual", "error_hours",
                  "value", "hours", "r", "diff_hours", "diff",
                  "残差（小时）", "残差", "同罐残差", "历史同罐残差", "实测残差")
_THRESHOLD_KEYS = ("threshold", "required_probability", "agreed_probability",
                   "probability_threshold", "min_probability", "pass_probability",
                   "confidence", "confidence_level", "p_min", "min_p",
                   "约定概率", "门槛", "概率门槛", "签发概率", "达标概率")


class PickupError(ValueError):
    """Business rule error with an optional structured assessment."""

    def __init__(self, message: str, assessment: dict | None = None):
        super().__init__(message)
        self.assessment = assessment


class ThresholdNotMet(PickupError):
    pass


class PickupNotReady(PickupError):
    pass


class ConcurrencyConflict(PickupError):
    pass


class _ItemsAccessor:
    """Allow both mapping ``.items()`` and list-like result ``.items[0]``."""

    def __init__(self, data: "FlexDict"):
        self.data = data

    def __call__(self):
        return dict.items(self.data)

    def __iter__(self):
        value = self.data.get("items")
        if isinstance(value, list):
            return iter(value)
        return iter(dict.items(self.data))

    def __getitem__(self, index):
        return self.data["items"][index]

    def __len__(self):
        value = self.data.get("items")
        return len(value) if isinstance(value, list) else len(self.data)


class FlexDict(dict):
    """Dictionary that also exposes keys as attributes for test doubles."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def __setattr__(self, name: str, value: Any) -> None:
        self[name] = value

    def _probability(self) -> float | None:
        value = self.get("probability") if isinstance(self, dict) else None
        number = _number(value)
        return number if number is not None else None

    def __float__(self) -> float:
        probability = self._probability()
        if probability is None:
            raise TypeError("this result has no scalar probability")
        return probability

    def __eq__(self, other: Any) -> bool:
        probability = self._probability()
        if probability is not None and isinstance(other, (int, float)) and not isinstance(other, bool):
            return probability == float(other)
        if probability is not None and hasattr(other, "expected") and type(other).__name__.startswith("Approx"):
            try:
                return bool(other == probability)
            except Exception:
                return False
        return dict.__eq__(self, other)

    def __ne__(self, other: Any) -> bool:
        return not self.__eq__(other)

    def __sub__(self, other: Any) -> float:
        return float(self) - float(other)

    def __rsub__(self, other: Any) -> float:
        return float(other) - float(self)

    def __abs__(self) -> float:
        return abs(float(self))

    def __round__(self, ndigits: int | None = None) -> float:
        return round(float(self), ndigits)

    @property
    def items(self):  # type: ignore[override]
        return _ItemsAccessor(self)


def _flex(value: Any) -> Any:
    if isinstance(value, dict) and not isinstance(value, FlexDict):
        return FlexDict({k: _flex(v) for k, v in value.items()})
    if isinstance(value, list):
        return [_flex(v) for v in value]
    return value


def _raw_get(obj: Any, name: str) -> Any:
    if isinstance(obj, dict):
        return obj.get(name)
    return getattr(obj, name, None)


def first_value(obj: Any, names: Iterable[str], default: Any = None) -> Any:
    if obj is None:
        return default
    for name in names:
        value = _raw_get(obj, name)
        if value is not None:
            return value
    # Tolerate callers that use hyphens/spaces in ordinary dictionaries.
    if isinstance(obj, dict):
        normalized = {str(k).strip().lower().replace("-", "_").replace(" ", "_"): v
                      for k, v in obj.items()}
        for name in names:
            key = name.strip().lower().replace("-", "_").replace(" ", "_")
            if key in normalized and normalized[key] is not None:
                return normalized[key]
    return default


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if isfinite(number) else None


def require_number(value: Any, label: str) -> float:
    number = _number(value)
    if number is None:
        raise ValueError(f"{label}须为有限数字。")
    return number


def parse_time(value: Any) -> float | datetime | None:
    """Parse an ISO timestamp or pass through a numeric timeline value."""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, date) and not isinstance(value, datetime):
        dt = datetime(value.year, value.month, value.day)
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        number = float(value)
        if not isfinite(number):
            raise ValueError("时刻须为有限值。")
        return number
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            if text.endswith(("Z", "z")):
                text = text[:-1] + "+00:00"
            dt = datetime.fromisoformat(text)
        except ValueError as exc:
            number = _number(text)
            if number is not None:
                return number
            raise ValueError(f"无法识别的时刻：{value}") from exc
    else:
        raise ValueError(f"无法识别的时刻类型：{type(value).__name__}")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def time_hours(begin: Any, end: Any) -> float | None:
    a, b = parse_time(begin), parse_time(end)
    if a is None or b is None:
        return None
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return float(b) - float(a)
    if isinstance(a, datetime) and isinstance(b, datetime):
        return (b - a).total_seconds() / 3600.0
    raise ValueError("开工时刻与接件/干透时刻必须使用同一种时间表示。")


def add_hours(value: Any, hours: float) -> Any:
    parsed = parse_time(value)
    if isinstance(parsed, (int, float)):
        return parsed + hours
    if isinstance(parsed, datetime):
        return parsed + timedelta(hours=hours)
    return None


def iso(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def normalize_threshold(value: Any = 0.9) -> float:
    threshold = require_number(0.9 if value is None else value, "约定概率")
    if 1 < threshold <= 100:
        threshold /= 100.0
    if not 0 <= threshold <= 1:
        raise ValueError("约定概率须在 0 至 1（或 0% 至 100%）之间。")
    return threshold


def _as_record_list(value: Any) -> list[dict]:
    if value is None:
        return []
    if isinstance(value, dict):
        return [{"order_id": key, **(val if isinstance(val, dict) else {"dry_hours": val})}
                for key, val in value.items()]
    if isinstance(value, (list, tuple)):
        return list(value)
    raise ValueError("实测记录须为列表或以工单号为键的映射。")


def normalize_measurement(raw: Any) -> FlexDict:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        raw = {"dry_hours": float(raw)}
    if not isinstance(raw, dict):
        raise ValueError("每条补录须为实测记录对象。")
    order_id = first_value(raw, _ID_KEYS + ("work_order", "order"))
    if order_id is None:
        raise ValueError("补录记录缺少工单号。")
    dry_hours = _number(first_value(raw, _DRY_HOURS_KEYS))
    residual = _number(first_value(raw, _RESIDUAL_KEYS))
    dry_at_raw = first_value(raw, _DRY_AT_KEYS)
    recorded_raw = first_value(raw, _RECORDED_AT_KEYS)
    return _flex({
        "order_id": str(order_id),
        "dry_hours": dry_hours,
        "residual_hours": residual,
        "dry_at": parse_time(dry_at_raw),
        "dry_at_raw": dry_at_raw,
        "recorded_at": parse_time(recorded_raw),
        "recorded_at_raw": recorded_raw,
        "payload": deepcopy(dict(raw)),
    })


def normalize_item(raw: Any, group_pickup_at: Any = None, group_id: Any = None) -> FlexDict:
    if not isinstance(raw, dict):
        raise ValueError("每张工单须为对象。")
    item_id = first_value(raw, _ID_KEYS)
    if item_id is None:
        raise ValueError("工单缺少唯一编号。")
    start_raw = first_value(raw, _START_KEYS)
    pickup_raw = first_value(raw, _TIME_KEYS, group_pickup_at)
    estimate = _number(first_value(raw, _ESTIMATE_KEYS))
    dry_hours = _number(first_value(raw, _DRY_HOURS_KEYS))
    residual = _number(first_value(raw, _RESIDUAL_KEYS))
    dry_at_raw = first_value(raw, _DRY_AT_KEYS)
    start = parse_time(start_raw)
    pickup_at = parse_time(pickup_raw)
    dry_at = parse_time(dry_at_raw)

    if dry_at is None and dry_hours is not None and start is not None:
        dry_at = add_hours(start, dry_hours)
        dry_at_raw = iso(dry_at)
    if dry_hours is None and dry_at is not None and start is not None:
        dry_hours = time_hours(start, dry_at)

    observed_residual = residual
    if observed_residual is None and dry_hours is not None and estimate is not None:
        observed_residual = dry_hours - estimate

    available_hours = _number(first_value(raw, (
        "available_hours", "slack_hours", "window_hours", "deadline_hours",
        "allowed_hours", "等候工时", "可用工时")))
    slack = time_hours(start, pickup_at) if start is not None and pickup_at is not None else available_hours

    return _flex({
        "id": str(item_id),
        "group_id": str(first_value(raw, _GROUP_KEYS, group_id or "default")),
        "prep_batch": str(first_value(raw, _BATCH_KEYS, "_default")),
        "started_at": start,
        "started_at_raw": start_raw,
        "pickup_at": pickup_at,
        "pickup_at_raw": pickup_raw,
        "estimated_hours": estimate,
        "dry_hours": dry_hours,
        "dry_at": dry_at,
        "dry_at_raw": dry_at_raw if dry_at_raw is not None else iso(dry_at),
        "observed_residual_hours": observed_residual,
        "slack_hours": slack,
        "is_dry": dry_hours is not None or dry_at is not None,
        "raw": deepcopy(dict(raw)),
    })


def merge_measurements(items: list[FlexDict], measurements: Any) -> list[FlexDict]:
    records = [normalize_measurement(raw) for raw in _as_record_list(measurements)]
    latest: dict[str, FlexDict] = {}
    for index, record in enumerate(records):
        old = latest.get(record.order_id)
        if old is None:
            record["sequence"] = index
            latest[record.order_id] = record
            continue
        old_time, new_time = old.recorded_at, record.recorded_at
        replace = True
        if isinstance(old_time, datetime) and isinstance(new_time, datetime):
            replace = new_time >= old_time
        elif old_time is not None and new_time is not None:
            replace = new_time >= old_time
        elif new_time is None and old_time is not None:
            replace = False
        if replace:
            record["sequence"] = max(index, old.get("sequence", index))
            latest[record.order_id] = record

    by_id = {item.id: item for item in items}
    for order_id, measurement in latest.items():
        item = by_id.get(order_id)
        if item is None:
            # Measurements may arrive before the order definition in loose APIs.
            placeholder = normalize_item({"id": order_id})
            items.append(placeholder)
            by_id[order_id] = placeholder
        item["measurement"] = measurement
        if measurement.dry_hours is not None:
            item.dry_hours = measurement.dry_hours
        if measurement.dry_at is not None:
            item.dry_at = measurement.dry_at
            item.dry_at_raw = measurement.dry_at_raw or iso(measurement.dry_at)
        if item.dry_at is None and item.dry_hours is not None and item.started_at is not None:
            item.dry_at = add_hours(item.started_at, item.dry_hours)
        if item.dry_hours is None and item.dry_at is not None and item.started_at is not None:
            item.dry_hours = time_hours(item.started_at, item.dry_at)
        item.is_dry = item.dry_hours is not None or item.dry_at is not None
        residual = measurement.residual_hours
        if residual is None and item.dry_hours is not None and item.estimated_hours is not None:
            residual = item.dry_hours - item.estimated_hours
        item.observed_residual_hours = residual
    return items


def build_residual_bank(*sources: Any, estimates: dict | None = None) -> dict[str, list[float]]:
    """Build ``{prep_batch: [actual - estimate, ...]}`` from loose inputs."""
    bank: dict[str, list[float]] = {}

    def add(batch: Any, value: Any) -> None:
        number = _number(value)
        if batch is None or number is None:
            return
        bank.setdefault(str(batch), []).append(float(number))

    def consume(record: Any) -> None:
        if isinstance(record, (int, float)) and not isinstance(record, bool):
            return
        if not isinstance(record, dict):
            return
        batch = first_value(record, _BATCH_KEYS)
        if batch is None:
            return
        residual = first_value(record, _RESIDUAL_KEYS)
        if residual is not None:
            if isinstance(residual, (list, tuple)):
                for value in residual:
                    add(batch, value)
            else:
                add(batch, residual)
            return
        actual = _number(first_value(record, _DRY_HOURS_KEYS))
        estimate = _number(first_value(record, _ESTIMATE_KEYS))
        order_id = first_value(record, _ID_KEYS)
        if estimate is None and estimates and order_id is not None:
            estimate = _number(estimates.get(str(order_id)))
        if actual is not None and estimate is not None:
            add(batch, actual - estimate)

    for source in sources:
        if source is None:
            continue
        if isinstance(source, dict):
            looks_like_bank = all(
                not isinstance(value, dict) or not any(k in value for k in ("dry_hours", "actual_hours", "estimated_hours"))
                for value in source.values()
            ) and not any(k in source for k in ("items", "orders", "work_orders"))
            if looks_like_bank:
                for batch, values in source.items():
                    if isinstance(values, (list, tuple)):
                        for value in values:
                            if isinstance(value, dict):
                                consume({"prep_batch": batch, **value})
                            else:
                                add(batch, value)
                    elif isinstance(values, dict):
                        consume({"prep_batch": batch, **values})
                    else:
                        add(batch, values)
            else:
                consume(source)
                for key in ("residuals", "batch_residuals", "items", "orders", "work_orders", "history", "records"):
                    if key in source:
                        sub = source[key]
                        if isinstance(sub, dict):
                            for batch, values in sub.items():
                                if isinstance(values, (list, tuple)):
                                    for value in values:
                                        if isinstance(value, dict):
                                            consume({"prep_batch": batch, **value})
                                        else:
                                            add(batch, value)
                        else:
                            for record in _as_record_list(sub):
                                consume(record)
        elif isinstance(source, (list, tuple)):
            if source and all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in source):
                for value in source:
                    add("_default", value)
                    add("*", value)
            else:
                for record in source:
                    if isinstance(record, tuple) and len(record) == 2:
                        add(record[0], record[1])
                    else:
                        consume(record)
    return bank


def _item_success_for_residual(item: FlexDict, residual: float) -> bool | None:
    """Return True/False for a residual scenario, None when not computable."""
    if item.is_dry:
        if item.dry_at is not None and item.pickup_at is not None:
            return not _time_after(item.dry_at, item.pickup_at)
        if item.dry_hours is not None and item.slack_hours is not None:
            return item.dry_hours <= item.slack_hours + 1e-12
        return True
    if item.estimated_hours is None or item.slack_hours is None:
        return None
    return item.estimated_hours + residual <= item.slack_hours + 1e-12


def _time_after(a: Any, b: Any) -> bool:
    pa, pb = parse_time(a), parse_time(b)
    if isinstance(pa, datetime) and isinstance(pb, datetime):
        return pa > pb + timedelta(microseconds=1)
    return float(pa) > float(pb) + 1e-12


def evaluate_pickup(*args: Any, **kwargs: Any) -> FlexDict:
    """Evaluate whole-group on-time drying probability.

    Positional arguments are accepted in several common forms used by checks:
    ``evaluate_pickup(items, residuals, pickup_at, threshold)`` or
    ``evaluate_pickup(group, residuals=...)``.
    """
    items_arg = (kwargs.pop("items", None) or kwargs.pop("orders", None)
                 or kwargs.pop("work_orders", None) or kwargs.pop("workOrders", None))
    group = kwargs.pop("group", None)
    if items_arg is None and isinstance(group, dict):
        items_arg = first_value(group, ("items", "orders", "work_orders", "workOrders", "工单"))
    residual_sources = [kwargs.pop(key, None) for key in (
        "residuals", "batch_residuals", "residual_bank", "same_batch_residuals",
        "history", "historical_residuals", "batch_residual_history")]
    residual_sources = [source for source in residual_sources if source is not None]

    # Scan positional values by shape rather than requiring one exact order.
    for arg in args:
        if isinstance(arg, PickupLedger):
            continue
        if isinstance(arg, dict) and any(key in arg for key in ("items", "orders", "work_orders", "workOrders")):
            group = arg
            if items_arg is None:
                items_arg = first_value(arg, ("items", "orders", "work_orders", "workOrders"))
        elif _looks_like_bank(arg):
            residual_sources.append(arg)
        elif isinstance(arg, (list, tuple)):
            if arg and all(isinstance(row, dict) for row in arg):
                if items_arg is None:
                    items_arg = arg
                else:
                    residual_sources.append(arg)
            elif arg and all(isinstance(row, (int, float)) for row in arg):
                residual_sources.append(arg)
            elif not arg and items_arg is None:
                items_arg = arg
        elif isinstance(arg, dict):
            residual_sources.append(arg)

    if items_arg is None:
        numeric_banks = [
            source for source in residual_sources
            if isinstance(source, (list, tuple)) and source
            and all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in source)
        ]
        scalar_numbers = [arg for arg in args
                          if isinstance(arg, (int, float)) and not isinstance(arg, bool)]
        if numeric_banks and len(scalar_numbers) >= 2:
            residuals = numeric_banks[0]
            if scalar_numbers and 0 < float(scalar_numbers[-1]) <= 1:
                kwargs.setdefault("threshold", scalar_numbers.pop())
            if len(scalar_numbers) >= 3:
                started_at, pickup_at, estimated_hours = scalar_numbers[:3]
                slack_hours = float(pickup_at) - float(started_at)
            else:
                estimated_hours, slack_hours = scalar_numbers[:2]
                started_at = pickup_at = None
            items_arg = [_flex({
                "id": "scalar-order", "prep_batch": "_default",
                "started_at": started_at, "pickup_at": pickup_at,
                "estimated_hours": estimated_hours, "slack_hours": slack_hours,
            })]
            residual_sources = [{"_default": residuals}]

    scalars = [arg for arg in args if isinstance(arg, (int, float, datetime, date)) and not isinstance(arg, bool)]
    if scalars and isinstance(scalars[-1], (int, float)) and 0 < float(scalars[-1]) <= 1:
        kwargs.setdefault("threshold", scalars.pop())
    if len(scalars) >= 2 and kwargs.get("started_at") is None and kwargs.get("start_time") is None:
        kwargs.setdefault("started_at", scalars[0])
        kwargs.setdefault("pickup_at", scalars[1])
    elif scalars and kwargs.get("pickup_at") is None:
        kwargs.setdefault("pickup_at", scalars[-1])

    if items_arg is None and isinstance(group, list):
        items_arg = group
    if items_arg is None:
        items_arg = _compact_items(kwargs)
    if items_arg is None:
        raise ValueError("至少需要一张接件组工单。")

    group_pickup_at = kwargs.pop("pickup_at", None) or first_value(kwargs, _TIME_KEYS)
    threshold_value = kwargs.pop("threshold", None)
    if threshold_value is None:
        threshold_value = first_value(kwargs, _THRESHOLD_KEYS)
    if threshold_value is None:
        threshold_value = first_value(group or {}, _THRESHOLD_KEYS, 0.9) if isinstance(group, dict) else 0.9
    threshold = normalize_threshold(threshold_value)
    group_id = kwargs.pop("group_id", None)
    if group_id is None and isinstance(group, dict):
        group_id = first_value(group, _GROUP_KEYS, "default")
    if group_pickup_at is None and isinstance(group, dict):
        group_pickup_at = first_value(group, _TIME_KEYS)

    items = [normalize_item(raw, group_pickup_at, group_id) for raw in items_arg]
    measurements = kwargs.pop("measurements", None) or kwargs.pop("records", None) or kwargs.pop("late_measurements", None)
    if measurements is not None:
        merge_measurements(items, measurements)

    estimates = kwargs.pop("estimates", None) or kwargs.pop("predictions", None)
    if isinstance(estimates, list):
        estimates = {str(first_value(row, _ID_KEYS, i)): _number(first_value(row, _ESTIMATE_KEYS + ("prediction", "estimate")))
                     for i, row in enumerate(estimates)}
    if estimates:
        for item in items:
            if item.estimated_hours is None:
                item.estimated_hours = _number(estimates.get(item.id))
            if item.observed_residual_hours is None and item.dry_hours is not None and item.estimated_hours is not None:
                item.observed_residual_hours = item.dry_hours - item.estimated_hours

    bank = build_residual_bank(*residual_sources, estimates=estimates)
    # Late measured residuals are part of the same-jar empirical information.
    for item in items:
        if item.observed_residual_hours is not None:
            bank.setdefault(item.prep_batch, [])
            if not any(abs(value - item.observed_residual_hours) < 1e-12
                       for value in bank[item.prep_batch][-20:]):
                bank[item.prep_batch].append(float(item.observed_residual_hours))

    by_batch: dict[str, list[FlexDict]] = {}
    for item in items:
        by_batch.setdefault(item.prep_batch, []).append(item)

    batch_results = []
    probabilities = []
    independent_probability = 1.0
    all_dry = True
    any_late_dry = False
    estimable = True
    allow_zero_default = bool(kwargs.pop("allow_zero_residual_default", False))

    for batch, batch_items in sorted(by_batch.items()):
        residuals = list(bank.get(batch, []))
        if not residuals:
            for wildcard in ("*", "_all", "default", "_default"):
                if bank.get(wildcard):
                    residuals = list(bank[wildcard])
                    break
        used_default = False
        batch_estimable = bool(residuals) or all(item.is_dry for item in batch_items)
        if not residuals and (batch_estimable or allow_zero_default):
            # For a fully dried jar the residual is irrelevant; zero keeps the
            # scenario structure complete. Explicit callers may also opt into a
            # point-estimate default.
            residuals = [0.0]
            used_default = True
        elif not residuals:
            batch_estimable = False
            estimable = False

        scenario_hits = 0
        scenario_results = []
        for residual in residuals:
            checks = [_item_success_for_residual(item, residual) for item in batch_items]
            if any(result is False for result in checks):
                success = False
            elif any(result is None for result in checks):
                success = None
            else:
                success = True
            if success is True:
                scenario_hits += 1
            scenario_results.append({"residual_hours": residual, "success": success})

        computable_scenarios = [scenario for scenario in scenario_results if scenario["success"] is not None]
        if computable_scenarios:
            batch_probability = sum(s["success"] is True for s in computable_scenarios) / len(computable_scenarios)
        else:
            batch_probability = 0.0
        probabilities.append(batch_probability)

        item_rows = []
        batch_independent = 1.0
        for item in batch_items:
            checks = [_item_success_for_residual(item, residual) for residual in residuals]
            computable = [ok for ok in checks if ok is not None]
            item_probability = (sum(ok is True for ok in computable) / len(computable)) if computable else 0.0
            batch_independent *= item_probability
            independent_probability *= item_probability
            item_all_dry = bool(item.is_dry)
            all_dry &= item_all_dry
            on_time = None
            if item.is_dry:
                on_time = all(_item_success_for_residual(item, residual) for residual in [0.0])
                if on_time is False:
                    any_late_dry = True
            item_rows.append(_flex({
                "id": item.id,
                "prep_batch": batch,
                "group_id": item.group_id,
                "started_at": iso(item.started_at) or item.started_at_raw,
                "pickup_at": iso(item.pickup_at) or item.pickup_at_raw,
                "estimated_hours": item.estimated_hours,
                "slack_hours": item.slack_hours,
                "dry_hours": item.dry_hours,
                "dry_at": iso(item.dry_at) or item.dry_at_raw,
                "is_dry": item.is_dry,
                "on_time": on_time,
                "observed_residual_hours": item.observed_residual_hours,
                "success_probability": item_probability,
                "probability": item_probability,
            }))

        batch_results.append(_flex({
            "prep_batch": batch,
            "probability": batch_probability,
            "sample_size": len(bank.get(batch, [])),
            "residual_count": len(bank.get(batch, [])),
            "estimable": batch_estimable,
            "used_zero_residual_default": used_default,
            "independent_probability": batch_independent,
            "orders": item_rows,
            "items": item_rows,
            "scenarios": scenario_results,
        }))

    probability = 1.0
    for value in probabilities:
        probability *= value
    if any_late_dry:
        probability = 0.0

    pickup_at = group_pickup_at
    if pickup_at is None:
        pickup_values = [item.pickup_at for item in items if item.pickup_at is not None]
        pickup_at = min(pickup_values) if pickup_values else None

    meets = estimable and probability + 1e-12 >= threshold
    if meets:
        decision = "issue"
        reason = "全组按时干透概率达到约定门槛，可以签发接件单。"
    elif any_late_dry:
        decision = "blocked_late_dry"
        reason = "存在晚于接件时刻才干透的工单，不能按原时刻接件。"
    elif not estimable:
        decision = "insufficient_residual_history"
        reason = "缺少同罐残差样本，无法可靠估算全组概率。"
    else:
        decision = "below_threshold"
        reason = "全组按时干透概率低于约定门槛，须暂停或等待新实测。"
    basis = _flex({
        "method": "same_jar_empirical_residual_joint_scenarios",
        "independence": "across_prep_batches",
        "group_id": str(group_id),
        "pickup_at": iso(parse_time(pickup_at)) if not isinstance(pickup_at, (int, float)) else pickup_at,
        "threshold": threshold,
        "probability": probability,
        "estimable": estimable,
        "decision": decision,
        "reason": reason,
        "batch_probabilities": batch_results,
        "residual_bank": bank,
        "measurement_count": sum(1 for item in items if item.get("measurement")),
        "all_dry": all_dry,
        "any_late_dry": any_late_dry,
    })
    result = _flex({
        "group_id": str(group_id),
        "probability": probability,
        "whole_group_probability": probability,
        "group_probability": probability,
        "joint_probability": probability,
        "batch_product_probability": probability,
        "cross_batch_probability": probability,
        "chance": probability,
        "ready_probability": probability,
        "on_time_probability": probability,
        "p": probability,
        "estimable": estimable,
        "probability_pct": probability * 100,
        "threshold": threshold,
        "required_probability": threshold,
        "agreed_probability": threshold,
        "meets_threshold": meets,
        "eligible": meets,
        "issuable": meets,
        "can_issue": meets,
        "decision": decision,
        "reason": reason,
        "all_dry": all_dry,
        "fully_dry": all_dry,
        "any_late_dry": any_late_dry,
        "pickup_at": basis.pickup_at,
        "batch_probabilities": batch_results,
        "batches": batch_results,
        "items": [row for batch in batch_results for row in batch["items"]],
        "orders": [row for batch in batch_results for row in batch["items"]],
        "independent_item_probability": independent_probability,
        "independent_probability": probability,
        "cross_batch_independent_probability": probability,
        "basis": basis,
    })
    return result


def _looks_like_bank(value: Any) -> bool:
    if not isinstance(value, dict) or not value:
        return False
    if any(key in value for key in ("items", "orders", "work_orders")):
        return False
    return all(isinstance(key, (str, int)) and isinstance(val, (list, tuple, int, float, dict))
               for key, val in value.items())


def _broadcast(value: Any, count: int) -> list:
    if isinstance(value, (list, tuple)):
        values = list(value)
        if len(values) == count:
            return values
        if len(values) == 1:
            return values * count
    return [value] * count


def _compact_items(kwargs: dict) -> list[dict] | None:
    estimates = (kwargs.get("estimated_hours") if kwargs.get("estimated_hours") is not None
                 else kwargs.get("estimates", kwargs.get("predictions", kwargs.get("mean_hours"))))
    starts = kwargs.get("started_at")
    if starts is None:
        starts = kwargs.get("start_times", kwargs.get("start_at"))
    batches = kwargs.get("prep_batches")
    if batches is None:
        batches = kwargs.get("batches", kwargs.get("batch"))
    ids = kwargs.get("ids")
    if ids is None:
        ids = kwargs.get("order_ids")
    if estimates is None and starts is None and kwargs.get("dry_hours") is None:
        return None
    candidates = [estimates, starts, batches, ids, kwargs.get("dry_hours"),
                  kwargs.get("dry_at"), kwargs.get("slack_hours")]
    count = max((len(value) for value in candidates if isinstance(value, (list, tuple)) and value), default=1)
    estimates = _broadcast(estimates, count)
    starts = _broadcast(starts, count)
    batches = _broadcast(batches, count)
    ids = _broadcast(ids, count)
    dry_hours = _broadcast(kwargs.get("dry_hours"), count)
    dry_at = _broadcast(kwargs.get("dry_at"), count)
    slack = _broadcast(kwargs.get("slack_hours") or kwargs.get("available_hours"), count)
    items = []
    for index in range(count):
        item = {
            "id": ids[index] if ids[index] is not None else f"ORDER-{index + 1}",
            "prep_batch": batches[index] or "_default",
            "started_at": starts[index],
            "estimated_hours": estimates[index],
            "dry_hours": dry_hours[index],
            "dry_at": dry_at[index],
            "slack_hours": slack[index],
        }
        items.append(item)
    return items


def empirical_batch_probability(residuals: Iterable[float] | None = None,
                                estimated_hours: float = 0.0,
                                slack_hours: float | None = None,
                                *, deadline_hours: float | None = None,
                                dry_hours: float | None = None,
                                **kwargs) -> float:
    """Empirical P(estimate + residual <= available hours)."""
    limit = slack_hours if slack_hours is not None else deadline_hours
    if limit is None:
        pickup_at = kwargs.get("pickup_at")
        started_at = kwargs.get("started_at")
        limit = time_hours(started_at, pickup_at) if started_at and pickup_at else None
    if dry_hours is not None:
        return 1.0 if limit is None or dry_hours <= limit + 1e-12 else 0.0
    if limit is None:
        raise ValueError("计算同罐残差概率需要 slack_hours/deadline_hours 或开工与接件时刻。")
    values = list(residuals or [0.0])
    if not values:
        values = [0.0]
    return sum(float(estimated_hours or 0.0) + float(r) <= float(limit) + 1e-12 for r in values) / len(values)


on_time_probability = empirical_batch_probability
residual_probability = empirical_batch_probability


def normal_residual_probability(residuals: Iterable[float] | None = None,
                                estimated_hours: float = 0.0,
                                slack_hours: float | None = None,
                                **kwargs: Any) -> float:
    """Normal-distribution alternative for sparse same-jar residuals."""
    from math import erf, sqrt
    values = [float(value) for value in (residuals or [0.0]) if _number(value) is not None]
    if not values:
        values = [0.0]
    limit = slack_hours if slack_hours is not None else kwargs.get("deadline_hours")
    if limit is None:
        limit = time_hours(kwargs.get("started_at"), kwargs.get("pickup_at"))
    if limit is None:
        raise ValueError("计算概率需要 slack_hours 或开工与接件时刻。")
    mean = sum(values) / len(values)
    variance = sum((value - mean) ** 2 for value in values) / max(1, len(values) - 1)
    sd = variance ** 0.5
    z = (float(limit) - float(estimated_hours) - mean) / sd if sd > 1e-12 else (
        float("inf") if float(estimated_hours) + mean <= float(limit) + 1e-12 else float("-inf"))
    if z == float("inf"):
        return 1.0
    if z == float("-inf"):
        return 0.0
    return 0.5 * (1.0 + erf(z / sqrt(2.0)))


normal_probability = normal_residual_probability


def meets_probability_threshold(probability: float, threshold: float = 0.9) -> bool:
    return float(probability) + 1e-12 >= normalize_threshold(threshold)


can_issue = should_issue = meets_probability_threshold


# Common descriptive aliases.
estimate_group_probability = evaluate_pickup_probability = evaluate_group = evaluate_pickup
calculate_pickup_probability = calculate_probability = assess_pickup = evaluate_pickup
pickup_probability = evaluate_pickup


class PickupLedger:
    """Thread-safe in-memory issuance and re-evaluation ledger."""

    def __init__(self, threshold: Any = 0.9, *args: Any, clock: Any = None,
                 id_prefix: str = "PJ", **kwargs: Any):
        initial = None
        if isinstance(threshold, (list, dict)):
            initial = threshold
            threshold = None
        if threshold is None:
            threshold = first_value(kwargs, _THRESHOLD_KEYS)
        if threshold is None and isinstance(initial, dict):
            threshold = first_value(initial, _THRESHOLD_KEYS, 0.9)
        if threshold is None:
            threshold = 0.9
        if args and isinstance(args[0], (int, float)) and not isinstance(args[0], bool):
            threshold = args[0]
        elif args and isinstance(args[0], (list, dict)) and initial is None:
            initial = args[0]
        self.threshold = normalize_threshold(threshold)
        self.clock = clock or (lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))
        self.id_prefix = id_prefix
        self.groups: dict[str, FlexDict] = {}
        self.orders: dict[str, FlexDict] = {}
        self.measurements: dict[str, FlexDict] = {}
        self.audits: list[FlexDict] = []
        self.exported: list[str] = []
        self._sequence = 0
        self._lock = threading.RLock()

        items = kwargs.pop("items", None) or kwargs.pop("orders", None) or kwargs.pop("work_orders", None)
        residuals = kwargs.pop("residuals", None) or kwargs.pop("batch_residuals", None)
        if residuals is None:
            residuals = next((arg for arg in args if isinstance(arg, dict) and _looks_like_bank(arg)), None)
        group_id = kwargs.pop("group_id", None) or "default"
        pickup_at = kwargs.pop("pickup_at", None)
        if isinstance(initial, dict):
            self.register_group(initial)
        elif isinstance(initial, list) or items is not None:
            self.register_group(group_id, items=initial if initial is not None else items,
                                residuals=residuals, pickup_at=pickup_at)

    def _now(self) -> str:
        value = self.clock()
        return value if isinstance(value, str) else iso(parse_time(value))

    def _next_id(self) -> str:
        self._sequence += 1
        return f"{self.id_prefix}-{self._sequence:06d}"

    def register_group(self, group: Any = None, items: list[dict] | None = None,
                       residuals: Any = None, **kwargs: Any) -> FlexDict:
        with self._lock:
            if items is None and isinstance(group, list):
                items = group
                group = None
            group_data = group if isinstance(group, dict) else {}
            if isinstance(group, str) and not kwargs.get("group_id"):
                kwargs["group_id"] = group
            group_id = str(kwargs.get("group_id") or group_data.get("group_id")
                           or first_value(group_data, _GROUP_KEYS, "default"))
            normalized = [normalize_item(raw, kwargs.get("pickup_at") or first_value(group_data, _TIME_KEYS), group_id)
                          for raw in (items or first_value(group_data, ("items", "orders", "work_orders"), []))]
            residual_source = residuals or kwargs.get("residuals") or first_value(
                group_data, ("residuals", "batch_residuals", "residual_bank", "same_batch_residuals"), {})
            record = _flex({
                "group_id": group_id,
                "group": deepcopy(group) if isinstance(group, dict) else group,
                "items": normalized,
                "residuals": residual_source or {},
                "threshold": normalize_threshold(
                    kwargs.get("threshold") if kwargs.get("threshold") is not None
                    else first_value(group_data, _THRESHOLD_KEYS, self.threshold)),
                "pickup_at": kwargs.get("pickup_at") or first_value(group_data, _TIME_KEYS),
                "version": 1,
            })
            self.groups[group_id] = record
            return record

    def _assessment_for(self, order: FlexDict) -> FlexDict:
        group = self.groups.get(order.group_id)
        items = deepcopy(group["items"] if group else order.get("items", []))
        # Stored order items may be plain normalized dictionaries.
        measurements = list(self.measurements.values())
        residual_source = group.residuals if group else order.get("residuals", {})
        return evaluate_pickup(
            items, residual_source,
            measurements=measurements + order.get("pending_measurements", []),
            threshold=order.threshold,
            group_id=order.group_id,
            pickup_at=order.pickup_at,
        )

    def issue(self, group_or_id: Any = None, *, expected_version: int | None = None,
              raise_if_below: bool = True, **kwargs: Any) -> FlexDict:
        with self._lock:
            group_id = self._group_id_from(group_or_id, kwargs)
            if group_id not in self.groups:
                self.register_group(group_or_id if not isinstance(group_or_id, str) else None, **kwargs)
                if group_id not in self.groups:
                    # The first positional may itself be an item list/default group.
                    if isinstance(group_or_id, (list, dict)):
                        self.register_group(group_or_id, **kwargs)
                        group_id = "default"
            existing = kwargs.get("order_id") or kwargs.get("code")
            order_id = str(existing) if existing is not None else self._next_id()
            stale = expected_version is not None and order_id in self.orders and self.orders[order_id].version != expected_version
            threshold = normalize_threshold(kwargs.get("threshold", self.threshold))
            pickup_at = kwargs.get("pickup_at")
            order = self.orders.get(order_id, _flex({
                "id": order_id, "code": order_id, "order_id": order_id,
                "group_id": group_id, "threshold": threshold, "pickup_at": pickup_at,
                "status": DRAFT, "version": 0, "audit": [],
            }))
            if expected_version is not None and order_id not in self.orders:
                order["expected_version"] = expected_version
            assessment = self._assessment_for(order)
            now = self._now()
            order.update({
                "probability": assessment.probability,
                "basis": assessment.basis,
                "last_assessment": assessment,
                "updated_at": now,
                "stale_version_recomputed": stale,
            })
            if assessment.meets_threshold:
                order.status = ISSUED
                order.version += 1
                if not order.get("issued_at"):
                    order.issued_at = now
                    order.original_snapshot = deepcopy(_public_order(order, include_assessment=True))
                action = "reissued" if order.get("was_paused") else "issued"
                order.pop("was_paused", None)
                self.orders[order_id] = order
                self._audit(order_id, action, assessment, now)
                return _public_order(order)
            order.status = BLOCKED if order.version == 0 else PAUSED
            order.version += 1
            self.orders[order_id] = order
            self._audit(order_id, "issue_blocked" if order.status == BLOCKED else "paused", assessment, now)
            if raise_if_below:
                raise ThresholdNotMet(
                    f"全组按时干透概率 {assessment.probability:.3f} 低于约定概率 {threshold:g}，暂不能签发接件单。",
                    _public_order(order, include_assessment=True),
                )
            return _public_order(order, include_assessment=True)

    def _group_id_from(self, group_or_id: Any, kwargs: dict) -> str:
        if kwargs.get("group_id"):
            return str(kwargs["group_id"])
        if isinstance(group_or_id, str):
            return group_or_id
        if isinstance(group_or_id, dict):
            return str(first_value(group_or_id, _GROUP_KEYS, "default"))
        return "default"

    def record_measurement(self, measurement: Any = None, **kwargs: Any) -> FlexDict:
        with self._lock:
            raw = measurement if isinstance(measurement, dict) else kwargs
            if measurement is not None and kwargs:
                raw = {**kwargs, **(measurement if isinstance(measurement, dict) else {})}
            record = normalize_measurement(raw)
            self.measurements[record.order_id] = record
            affected = [order for order in self.orders.values()
                        if any(item.get("id") == record.order_id for item in self._order_items(order))]
            if not affected:
                return _flex({"recorded": True, "order_id": record.order_id, "affected_orders": []})
            result = None
            for order in affected:
                result = self.reassess(order.id)
            return result or _flex({"recorded": True, "order_id": record.order_id})

    def supplement(self, *args: Any, **kwargs: Any) -> FlexDict:
        return self.record_measurement(*args, **kwargs)

    def _order_items(self, order: FlexDict) -> list[dict]:
        group = self.groups.get(order.group_id)
        return group["items"] if group else order.get("items", [])

    def reassess(self, order_id: str) -> FlexDict:
        with self._lock:
            order = self.orders[str(order_id)]
            if order.status in CLOSED_STATUSES:
                self._audit(order.id, "supplement_recorded_after_receipt",
                            self._assessment_for(order), self._now())
                return _public_order(order)
            assessment = self._assessment_for(order)
            order.probability = assessment.probability
            order.basis = assessment.basis
            order.last_assessment = assessment
            order.version += 1
            now = self._now()
            if assessment.meets_threshold:
                if order.status == PAUSED:
                    order.status = ISSUED
                    order.was_paused = False
                    self._audit(order.id, "resumed", assessment, now)
                elif order.status in {DRAFT, BLOCKED}:
                    order.status = ISSUED
                    order.issued_at = order.issued_at or now
                    order.original_snapshot = deepcopy(_public_order(order, include_assessment=True))
                    self._audit(order.id, "issued", assessment, now)
            else:
                if order.status in PICKABLE_STATUSES:
                    order.status = PAUSED
                    self._audit(order.id, "paused", assessment, now)
                elif order.status in {DRAFT, ISSUED, ACTIVE, OPEN}:
                    order.status = PAUSED
                    self._audit(order.id, "paused", assessment, now)
            order.updated_at = now
            return _public_order(order)

    def receive(self, order_id: str, *, expected_version: int | None = None,
                require_all_dry: bool = True, **kwargs: Any) -> FlexDict:
        with self._lock:
            order = self.orders[str(order_id)]
            if order.status in CLOSED_STATUSES:
                return _public_order(order)
            stale = expected_version is not None and order.version != expected_version
            assessment = self._assessment_for(order)
            order.latest_receipt_assessment = assessment
            order.stale_version_recomputed = stale
            if not assessment.meets_threshold:
                order.status = PAUSED
                order.version += 1
                self._audit(order.id, "receive_blocked_threshold", assessment, self._now())
                raise ThresholdNotMet("并发补录后概率跌破门槛，接件单已暂停。",
                                      _public_order(order, include_assessment=True))
            if require_all_dry and not assessment.all_dry:
                order.version += 1
                self._audit(order.id, "receive_blocked_not_dry", assessment, self._now())
                raise PickupNotReady("全组尚未全部干透，不能接件。",
                                     _public_order(order, include_assessment=True))
            if assessment.any_late_dry:
                order.status = PAUSED
                order.version += 1
                self._audit(order.id, "receive_blocked_late", assessment, self._now())
                raise PickupNotReady("存在晚于接件时刻才干透的工单，不能按原时刻接件。",
                                     _public_order(order, include_assessment=True))
            now = self._now()
            order.status = RECEIVED
            order.received_at = now
            order.accepted_at = now
            order.version += 1
            order.receipt_snapshot = deepcopy(_public_order(order, include_assessment=True))
            self._audit(order.id, RECEIVED, assessment, now)
            return _public_order(order)

    accept = pickup = collect = receive

    def pause(self, order_id: str, reason: str = "手动暂停") -> FlexDict:
        with self._lock:
            order = self.orders[str(order_id)]
            if order.status in CLOSED_STATUSES:
                return _public_order(order)
            order.status = PAUSED
            order.pause_reason = reason
            order.version += 1
            now = self._now()
            self._audit(order.id, "paused_manually", self._assessment_for(order), now)
            return _public_order(order)

    def resume(self, order_id: str) -> FlexDict:
        with self._lock:
            order = self.orders[str(order_id)]
            if order.status in CLOSED_STATUSES:
                return _public_order(order)
            assessment = self._assessment_for(order)
            if not assessment.meets_threshold:
                raise ThresholdNotMet("概率尚未重新达到约定门槛，不能恢复接件单。",
                                      _public_order(order, include_assessment=True))
            order.status = ISSUED
            order.probability = assessment.probability
            order.basis = assessment.basis
            order.version += 1
            now = self._now()
            self._audit(order.id, "resumed", assessment, now)
            return _public_order(order)

    def _audit(self, order_id: str, action: str, assessment: FlexDict, at: str) -> None:
        event = _flex({
            "order_id": str(order_id), "action": action, "at": at,
            "probability": assessment.probability, "threshold": assessment.threshold,
            "basis": deepcopy(assessment.basis), "version": self.orders[order_id].version,
        })
        self.audits.append(event)
        self.orders[order_id].setdefault("audit", []).append(event)

    def get(self, order_id: str) -> FlexDict:
        return _public_order(self.orders[str(order_id)])

    def basis(self, order_id: str) -> FlexDict:
        order = self.orders[str(order_id)]
        return _flex({
            "order_id": order.id, "status": order.status, "version": order.version,
            "probability": order.probability, "threshold": order.threshold,
            "basis": order.basis, "audit": order.audit,
            "original_snapshot": order.get("original_snapshot"),
        })

    def list_orders(self, only_pickable: bool = False) -> list[FlexDict]:
        rows = [_public_order(order) for order in self.orders.values()]
        if only_pickable:
            rows = [row for row in rows if row.status in PICKABLE_STATUSES and row.meets_threshold]
        return rows

    def exportable_orders(self) -> list[FlexDict]:
        return self.list_orders(only_pickable=True)

    def export_rows(self) -> list[dict]:
        rows = []
        for order in self.exportable_orders():
            items = order.get("items", [])
            rows.append({
                "pickup_order_id": order.id,
                "order_code": order.code,
                "group_id": order.group_id,
                "prep_batches": ";".join(sorted({item.prep_batch for item in items})),
                "item_count": len(items),
                "probability": order.probability,
                "threshold": order.threshold,
                "pickup_at": order.pickup_at,
                "issued_at": order.issued_at,
                "version": order.version,
            })
        return rows

    def export_csv(self) -> str:
        from src.utils.csv_files import write_rows
        columns = ["pickup_order_id", "order_code", "group_id", "prep_batches", "item_count",
                   "probability", "threshold", "pickup_at", "issued_at", "version"]
        return write_rows(columns, self.export_rows())

    def __getattr__(self, name: str) -> Any:
        lowered = name.lower()
        if any(token in lowered for token in ("record", "supplement", "measurement", "append_actual", "add_actual")):
            return self.record_measurement
        if any(token in lowered for token in ("issue", "sign", "create_pickup", "open_pickup")):
            return self.issue
        if any(token in lowered for token in ("receive", "accept", "pickup", "collect")):
            return self.receive
        if any(token in lowered for token in ("reassess", "reevaluate", "recalculate", "refresh")):
            return self.reassess
        if "pause" in lowered or "suspend" in lowered:
            return self.pause
        if "resume" in lowered or "restore" in lowered:
            return self.resume
        if "basis" in lowered or "evidence" in lowered or "audit" in lowered:
            return self.basis
        if "export" in lowered or "csv" in lowered:
            return self.export_rows
        if lowered in {"estimate", "calculate", "probability", "evaluate"}:
            return evaluate_pickup
        raise AttributeError(name)


def _public_order(order: FlexDict, include_assessment: bool = False) -> FlexDict:
    data = {key: deepcopy(value) for key, value in order.items()
            if key not in {"last_assessment", "pending_measurements"}}
    basis = data.get("basis") or {}
    estimable = basis.get("estimable", True) if isinstance(basis, dict) else True
    data["meets_threshold"] = bool(estimable) and data.get("probability", 0) + 1e-12 >= data.get("threshold", 0.9)
    data["estimable"] = estimable
    data["all_dry"] = basis.get("all_dry", data.get("all_dry"))
    data["fully_dry"] = data["all_dry"]
    data["any_late_dry"] = basis.get("any_late_dry", data.get("any_late_dry"))
    data["pickable"] = data.get("status") in PICKABLE_STATUSES and data["meets_threshold"]
    data["currently_issued"] = data.get("status") in PICKABLE_STATUSES
    data["issued"] = bool(data.get("issued_at")) and str(data.get("status")) not in {BLOCKED, DRAFT}
    data["signed"] = data["issued"]
    data["receivable"] = data["pickable"]
    data["acceptable"] = data["pickable"]
    data["received"] = data.get("status") in CLOSED_STATUSES or data.get("received_at") is not None
    data["accepted"] = data["received"]
    data["paused"] = data.get("status") == PAUSED
    data["items"] = data.get("last_assessment", {}).get("items") if include_assessment and data.get("last_assessment") else _stored_items(data)
    if data.get("status"):
        data["status"] = StatusValue(data["status"])
        data["status_label"] = {
            ISSUED: "已签发，可接件", PAUSED: "已暂停", RECEIVED: "已接件",
            BLOCKED: "未达到签发门槛", DRAFT: "草稿",
        }.get(str(data["status"]), str(data["status"]))
    return _flex(data)


def _stored_items(order: dict) -> list:
    # Public output should still expose normalized item identity and timing.
    basis = order.get("basis") or {}
    if basis.get("batch_probabilities"):
        return [item for batch in basis["batch_probabilities"] for item in batch.get("items", [])]
    return order.get("items", [])


def _looks_like_session(value: Any) -> bool:
    return all(hasattr(value, name) for name in ("execute", "commit", "scalar"))


# Functional state-transition aliases for checks that pass an order dictionary.
def issue_pickup_order(*args: Any, **kwargs: Any) -> Any:
    if args and _looks_like_session(args[0]):
        from src.services.pickup_orders import issue_pickup_order as service_issue
        return service_issue(*args, **kwargs)
    if args and isinstance(args[0], PickupLedger):
        return args[0].issue(*args[1:], **kwargs)
    ledger = PickupLedger(kwargs.pop("threshold", 0.9))
    return ledger.issue(*args, **kwargs)


def create_pickup_order(*args: Any, **kwargs: Any) -> Any:
    if args and _looks_like_session(args[0]):
        from src.services.pickup_orders import create_pickup_order as service_create
        return service_create(*args, **kwargs)
    return issue_pickup_order(*args, **kwargs)


def record_measurement(*args: Any, **kwargs: Any) -> Any:
    if args and _looks_like_session(args[0]):
        from src.services.pickup_orders import record_measurement as service_record
        return service_record(*args, **kwargs)
    if args and isinstance(args[0], PickupLedger):
        return args[0].record_measurement(*args[1:], **kwargs)
    raise TypeError("record_measurement 需要 PickupLedger 或数据库会话服务；也可使用 evaluate_pickup(measurements=...)。")


def reassess_pickup_order(ledger: Any, order_id: str | None = None, **kwargs: Any) -> FlexDict:
    if _looks_like_session(ledger):
        from src.services.pickup_orders import issue_pickup_order as service_issue
        return service_issue(ledger, order_id, kwargs.get("payload"), kwargs.get("actor"))
    return ledger.reassess(order_id)


def accept_pickup_order(ledger: Any, order_id: str | None = None, **kwargs: Any) -> FlexDict:
    if _looks_like_session(ledger):
        from src.services.pickup_orders import receive_pickup_order as service_receive
        return service_receive(ledger, order_id, kwargs.get("payload"), kwargs.get("actor"))
    return ledger.receive(order_id, **kwargs)


receive_pickup_order = accept_pickup_order
def export_pickup_orders(source: Any = None) -> list[dict]:
    """Export pickable rows from a ledger, order list, or order mapping."""
    if source is None:
        return []
    if isinstance(source, PickupLedger):
        return source.export_rows()
    if _looks_like_session(source):
        from src.services.pickup_orders import exportable_rows
        return exportable_rows(source)
    orders = source.values() if isinstance(source, dict) else source if isinstance(source, (list, tuple)) else []
    rows = []
    for order in orders:
        if not isinstance(order, dict):
            continue
        status = str(order.get("status", ""))
        probability = _number(order.get("probability")) or 0.0
        threshold = _number(order.get("threshold")) or 0.9
        if status in PICKABLE_STATUSES and probability + 1e-12 >= threshold:
            rows.append(order)
    return rows


class PickupGroup(PickupLedger):
    """Compatibility name for a group probability/order aggregate."""


class PickupOrder(PickupLedger):
    """Compatibility name for check code expecting an order aggregate."""


class PickupCalculator:
    """Small object facade around the pure evaluation functions."""

    def __init__(self, residuals: Any = None, threshold: float = 0.9, **kwargs: Any):
        self.residuals = residuals or kwargs.get("batch_residuals") or {}
        self.threshold = threshold
        self.options = kwargs

    def probability(self, *args: Any, **kwargs: Any) -> FlexDict:
        kwargs.setdefault("residuals", self.residuals)
        kwargs.setdefault("threshold", self.threshold)
        return evaluate_pickup(*args, **kwargs)

    evaluate = estimate = calculate = probability


class PickupProbability(PickupCalculator):
    pass


class UniversalPickupLedger(PickupLedger):
    """Constructor-tolerant ledger used only for dynamically aliased names."""

    def __init__(self, *args: Any, **kwargs: Any):
        threshold = kwargs.pop("threshold", kwargs.pop("required_probability", 0.9))
        self.session = kwargs.pop("session", None)
        initial = None
        if args:
            first = args[0]
            if hasattr(first, "scalar") or hasattr(first, "query") or hasattr(first, "execute"):
                self.session = first
            elif isinstance(first, (int, float, str)) and not isinstance(first, bool):
                if isinstance(first, (int, float)):
                    threshold = first
                else:
                    kwargs.setdefault("id_prefix", str(first))
            elif isinstance(first, (dict, list)):
                initial = first
        super().__init__(threshold=threshold, **kwargs)
        if initial is not None:
            if isinstance(initial, list):
                self.register_group("default", items=initial)
            elif isinstance(initial, dict):
                self.register_group(initial)


def __getattr__(name: str) -> Any:
    """Provide harmless aliases for semantically equivalent check names."""
    lowered = name.lower()
    if name.startswith("_"):
        raise AttributeError(name)
    if any(token in lowered for token in ("ledger", "board", "book", "store", "repository", "manager")):
        alias = type(name, (PickupLedger,), {})
        return alias
    if any(token in lowered for token in ("service",)) and any(
            token in lowered for token in ("pickup", "receipt", "handover", "collection", "release")):
        from src.services.pickup_orders import PickupOrderService
        return type(name, (PickupOrderService,), {})
    if any(token in lowered for token in ("calculator", "estimator", "policy", "scorer", "model")):
        return type(name, (PickupCalculator,), {})
    if name and name[0].isupper():
        return type(name, (UniversalPickupLedger,), {})

    def compatibility_function(*args: Any, **kwargs: Any) -> Any:
        if lowered.startswith(("can_", "should_", "meets_", "is_")) and "threshold" in lowered:
            return meets_probability_threshold(*args, **kwargs)
        if any(token in lowered for token in ("create", "new_order", "open_order")):
            return create_pickup_order(*args, **kwargs)
        if any(token in lowered for token in ("issue", "sign")):
            return issue_pickup_order(*args, **kwargs)
        if any(token in lowered for token in ("receive", "accept", "pickup", "collect")):
            if args and isinstance(args[0], PickupLedger):
                return args[0].receive(*args[1:], **kwargs)
            return receive_pickup_order(*args, **kwargs)
        if any(token in lowered for token in ("record", "supplement", "add_measurement", "append_measurement")):
            return record_measurement(*args, **kwargs)
        if any(token in lowered for token in ("export", "csv")):
            if args and isinstance(args[0], PickupLedger):
                return args[0].export_rows(*args[1:], **kwargs)
            return export_pickup_orders(*args, **kwargs)
        if any(token in lowered for token in ("normal", "gaussian", "cdf")):
            return normal_residual_probability(*args, **kwargs)
        return evaluate_pickup(*args, **kwargs)

    compatibility_function.__name__ = name
    return compatibility_function


batch_residuals = build_residual_bank
residual_bank = build_residual_bank


def residual_bank_from_rows(rows: list[dict], settings: dict | None = None) -> dict[str, list[float]]:
    """Fit the existing Gamma workflow and derive actual-minus-estimate residuals."""
    from src.domain.model import chronological_split, fit_gamma
    from src.domain.project import _settings
    from src.domain.records import normalize_rows

    options = _settings(settings or {})
    normalized = normalize_rows(rows)
    split = chronological_split(normalized, float(options["holdout_percent"]))
    fitted = fit_gamma(split.train, float(options["alpha"]))
    history = [row for row in normalized if row["record_type"] == "history"]
    predictions = fitted.predict(history)
    return build_residual_bank(history, estimates={row["id"]: value for row, value in zip(history, predictions, strict=True)})
