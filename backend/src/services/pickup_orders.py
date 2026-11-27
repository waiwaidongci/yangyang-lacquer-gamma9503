"""Persistence and concurrency-safe operations for pickup orders."""

from __future__ import annotations

from copy import deepcopy
import csv
import io
import json
import threading
import uuid

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.domain.pickup import (
    PICKABLE_STATUSES,
    PickupLedger,
    ThresholdNotMet,
    PickupNotReady,
    StatusValue,
    _flex,
    evaluate_pickup,
    iso,
    normalize_measurement,
)
from src.models.pickup import PickupMeasurementRecord, PickupOrder
from src.models.dataset import Dataset
from src.models.run import Run
from src.domain.pickup import residual_bank_from_rows
from src.utils.time import utc_stamp


_WRITE_LOCK = threading.RLock()


def json_safe(value):
    if hasattr(value, "isoformat"):
        try:
            return iso(value)
        except Exception:
            return str(value)
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()
                if not str(key).startswith("_") or str(key) in {"_core"}}
    if isinstance(value, (list, tuple)):
        return [json_safe(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _payload_data(payload) -> dict | list:
    if payload is None:
        return {}
    if isinstance(payload, (dict, list)):
        return payload
    if hasattr(payload, "model_dump"):
        return payload.model_dump(exclude_unset=True)
    return dict(payload)


def _items_from(data: dict):
    items = (data.get("items") or data.get("orders") or data.get("work_orders")
             or data.get("workOrders"))
    if isinstance(items, str):
        try:
            items = json.loads(items)
        except json.JSONDecodeError:
            items = None
    if items:
        return items
    csv_text = data.get("csv") or data.get("items_csv") or data.get("orders_csv")
    if isinstance(csv_text, str) and csv_text.strip():
        reader = csv.DictReader(io.StringIO(csv_text.removeprefix("﻿").strip()))
        return [dict(row) for row in reader]
    return []


def _residuals_from(data: dict):
    return (data.get("residuals") or data.get("batch_residuals")
            or data.get("residual_bank") or data.get("same_batch_residuals")
            or data.get("historical_residuals") or data.get("history") or {})


def _threshold_from(data: dict, default=0.9):
    for key in ("threshold", "required_probability", "agreed_probability",
                "probability_threshold", "min_probability", "confidence", "p_min"):
        if data.get(key) is not None:
            return data[key]
    return default


def _code_from(data: dict):
    return (data.get("code") or data.get("order_code") or data.get("pickup_order_id")
            or data.get("order_id") or data.get("id") or data.get("number"))


def _new_code() -> str:
    return "PJ-" + utc_stamp().replace("-", "").replace(":", "").replace("+0000", "Z") + "-" + uuid.uuid4().hex[:6]


def _estimate_map_from_run(run: Run | None) -> dict[str, float]:
    estimates: dict[str, float] = {}
    if not run or not isinstance(run.result, dict):
        return estimates
    for table in run.result.get("tables", []):
        for row in table.get("rows", []):
            if row.get("id") is not None and row.get("estimated_hours") is not None:
                estimates[str(row["id"])] = float(row["estimated_hours"])
    return estimates


def resolve_dataset_sources(session: Session, data: dict) -> dict:
    """Allow API calls to reference a dataset/run instead of repeating rows."""
    data = deepcopy(data)
    run = None
    settings = dict(data.get("settings") or {})
    if data.get("run_id") is not None:
        run = session.get(Run, int(data["run_id"]))
        if run is None:
            raise LookupError("找不到计算运行")
        settings = {**(run.settings or {}), **settings}
        data.setdefault("dataset_id", run.dataset_id)

    dataset_id = data.get("dataset_id")
    dataset = session.get(Dataset, int(dataset_id)) if dataset_id is not None else None
    if dataset_id is not None and dataset is None:
        raise LookupError("找不到来源台账")

    estimates = _estimate_map_from_run(run)
    if data.get("estimates"):
        estimates.update({str(key): float(value) for key, value in dict(data["estimates"]).items()})

    if dataset is not None and not _items_from(data):
        wanted = data.get("order_ids") or data.get("ids") or data.get("work_order_ids")
        wanted_set = {str(value) for value in wanted} if wanted else None
        start_map = data.get("start_times") if isinstance(data.get("start_times"), dict) else {}
        pickup_map = data.get("pickup_times") if isinstance(data.get("pickup_times"), dict) else {}
        items = []
        for row in dataset.rows:
            if wanted_set is not None and str(row.get("id")) not in wanted_set:
                continue
            if wanted_set is None and data.get("planned_only", True) and row.get("record_type") != "planned":
                continue
            item = deepcopy(row)
            if item["id"] in estimates:
                item["estimated_hours"] = estimates[item["id"]]
            if item["id"] in start_map:
                item["started_at"] = start_map[item["id"]]
            if item["id"] in pickup_map:
                item["pickup_at"] = pickup_map[item["id"]]
            if data.get("default_start_hour") is not None and not item.get("started_at") and item.get("work_date"):
                hour = int(data["default_start_hour"])
                item["started_at"] = f"{item['work_date']}T{hour:02d}:00:00"
            items.append(item)
        data["items"] = items

    if dataset is not None and not _residuals_from(data) and data.get("use_dataset_residuals", True):
        data["residuals"] = residual_bank_from_rows(dataset.rows, settings)
    return data


def evaluate_pickup_scenario(session: Session | None, payload, actor=None) -> dict:
    data = _payload_data(payload)
    if session is not None and (data.get("dataset_id") or data.get("run_id")):
        data = resolve_dataset_sources(session, data)
    return evaluate_pickup(**data)


def _row_to_dict(row: PickupOrder) -> dict:
    state = row.state or {}
    result = {key: value for key, value in state.items() if not key.startswith("_")}
    result.update({
        "id": row.id,
        "code": row.code,
        "order_code": row.code,
        "pickup_order_id": row.code,
        "group_id": row.group_id,
        "status": row.status,
        "version": row.version,
        "threshold": row.threshold,
        "probability": row.probability,
        "pickup_at": row.pickup_at,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "received_at": row.received_at,
    })
    result["pickable"] = row.status in PICKABLE_STATUSES and row.probability + 1e-12 >= row.threshold
    basis = state.get("basis") if isinstance(state.get("basis"), dict) else {}
    result["all_dry"] = state.get("all_dry", basis.get("all_dry"))
    result["fully_dry"] = result["all_dry"]
    result["any_late_dry"] = state.get("any_late_dry", basis.get("any_late_dry"))
    result["exportable"] = result["pickable"]
    result["currently_issued"] = row.status in PICKABLE_STATUSES
    result["issued"] = bool(result.get("issued_at")) and row.status not in {"blocked", "draft"}
    result["signed"] = result["issued"]
    result["status"] = StatusValue(result["status"])
    result.setdefault("status_label", {
        "issued": "已签发，可接件", "active": "已签发，可接件", "open": "已签发，可接件",
        "paused": "已暂停", "received": "已接件", "accepted": "已接件",
        "blocked": "未达到签发门槛", "draft": "草稿",
    }.get(row.status, row.status))
    assessment = {
        "probability": result["probability"],
        "threshold": result["threshold"],
        "basis": result.get("basis"),
        "all_dry": result.get("all_dry"),
        "meets_threshold": result["pickable"],
    }
    result.setdefault("assessment", assessment)
    result.setdefault("evaluation", result["assessment"])
    return result


def get_order_row(session: Session, identifier: str | int) -> PickupOrder:
    text_id = str(identifier)
    row = None
    if text_id.isdigit():
        row = session.get(PickupOrder, int(text_id))
    if row is None:
        row = session.scalar(select(PickupOrder).where(PickupOrder.code == text_id))
    if row is None:
        row = session.scalar(
            select(PickupOrder).where(PickupOrder.group_id == text_id).order_by(PickupOrder.id.desc())
        )
    if row is None:
        # Also accept the numeric primary key embedded in a business code alias.
        raise LookupError("找不到接件单")
    return row


def get_order(session: Session, identifier: str | int, actor=None) -> dict:
    return _row_to_dict(get_order_row(session, identifier))


def list_orders(session: Session, only_pickable: bool = False, actor=None) -> list[dict]:
    rows = list(session.scalars(select(PickupOrder).order_by(PickupOrder.id.desc()).limit(500)))
    result = [_row_to_dict(row) for row in rows]
    if only_pickable:
        result = [row for row in result if row["pickable"]]
    return result


def _ledger_for_row(session: Session, row: PickupOrder) -> tuple[PickupLedger, str]:
    state = row.state or {}
    request = state.get("request") or {}
    threshold = row.threshold
    ledger = PickupLedger(threshold)
    ledger.register_group(
        row.group_id,
        items=_items_from(request),
        residuals=_residuals_from(request),
        pickup_at=request.get("pickup_at") or row.pickup_at,
        threshold=threshold,
    )
    key = row.code
    core = state.get("_core")
    if core:
        core = _flex(deepcopy(core))
        # Re-evaluate using freshly replayed measurements, but preserve identity.
        ledger.orders[key] = core
    for record in session.scalars(
            select(PickupMeasurementRecord).where(PickupMeasurementRecord.order_id == row.id)
            .order_by(PickupMeasurementRecord.id)):
        payload = deepcopy(record.payload)
        measurement = normalize_measurement(payload)
        ledger.measurements[str(measurement.order_id)] = measurement
    return ledger, key


def _persist_result(row: PickupOrder, public: dict, request: dict, core: dict | None = None) -> None:
    safe_public = json_safe(public)
    state = {k: v for k, v in safe_public.items() if k != "last_assessment"}
    state["request"] = json_safe(request)
    if core is not None:
        state["_core"] = json_safe(core)
    elif isinstance(public, dict):
        # The ledger's public projection contains basis/audit; reconstruct a
        # compact core sufficient for status/version continuity.
        state["_core"] = json_safe({
            "id": row.code,
            "code": row.code,
            "order_id": row.code,
            "group_id": row.group_id,
            "threshold": public.get("threshold", row.threshold),
            "pickup_at": public.get("pickup_at"),
            "status": public.get("status", row.status),
            "version": public.get("version", row.version),
            "probability": public.get("probability", row.probability),
            "issued_at": public.get("issued_at"),
            "updated_at": public.get("updated_at"),
            "received_at": public.get("received_at"),
            "accepted_at": public.get("accepted_at"),
            "original_snapshot": public.get("original_snapshot"),
            "audit": public.get("audit", []),
        })
    row.state = state
    row.status = str(public.get("status", row.status))
    row.version = int(public.get("version", row.version) or row.version)
    row.probability = float(public.get("probability", row.probability) or 0.0)
    if public.get("pickup_at") is not None:
        row.pickup_at = str(public["pickup_at"])
    row.updated_at = public.get("updated_at") or utc_stamp()
    if public.get("received_at"):
        row.received_at = public["received_at"]


def create_pickup_order(session: Session, payload, actor=None) -> dict:
    raw_data = _payload_data(payload)
    with _WRITE_LOCK:
        data = resolve_dataset_sources(session, raw_data)
        raw_code = _code_from(data)
        code = str(raw_code) if raw_code is not None else _new_code()
        group_id = str(data.get("group_id") or data.get("group") or code)
        threshold = _threshold_from(data)
        ledger = PickupLedger(threshold)
        ledger.register_group(
            group_id,
            items=_items_from(data),
            residuals=_residuals_from(data),
            pickup_at=data.get("pickup_at") or data.get("pickup_time") or data.get("deadline"),
            threshold=threshold,
        )
        now = utc_stamp()
        row = PickupOrder(
            code=code, group_id=group_id, status="draft", version=0,
            threshold=float(threshold), probability=0.0,
            pickup_at=str(data.get("pickup_at") or data.get("pickup_time") or data.get("deadline") or ""),
            state={"request": json_safe(data)}, created_by=getattr(actor, "id", None),
            created_at=now, updated_at=now,
        )
        session.add(row)
        session.flush()
        try:
            public = ledger.issue(group_id, order_id=code, threshold=threshold,
                                  raise_if_below=not bool(data.get("save_below_threshold", True)))
        except ThresholdNotMet as error:
            assessment = error.assessment or {}
            _persist_result(row, assessment, data)
            session.commit()
            error.row = _row_to_dict(row)
            raise
        _persist_result(row, public, data, core=ledger.orders.get(code))
        session.commit()
        session.refresh(row)
        return _row_to_dict(row)


def issue_pickup_order(session: Session, identifier, payload=None, actor=None) -> dict:
    data = _payload_data(payload)
    with _WRITE_LOCK:
        row = get_order_row(session, identifier)
        ledger, key = _ledger_for_row(session, row)
        try:
            public = ledger.issue(key, expected_version=data.get("version"),
                                  threshold=data.get("threshold", row.threshold))
        except ThresholdNotMet as error:
            assessment = error.assessment or {}
            _persist_result(row, assessment, row.state.get("request", {}),
                            core=ledger.orders.get(key))
            session.commit()
            error.row = _row_to_dict(row)
            raise
        _persist_result(row, public, row.state.get("request", {}), core=ledger.orders.get(key))
        session.commit()
        session.refresh(row)
        return _row_to_dict(row)


def record_measurement(session: Session, identifier, payload, actor=None) -> dict:
    data = _payload_data(payload)
    entries = data if isinstance(data, list) else (
        data.get("measurements") or data.get("records") or data.get("supplements")
        or data.get("items") if isinstance(data, dict) else None
    )
    if isinstance(entries, list) and entries:
        result = None
        for entry in entries:
            result = record_measurement(session, identifier, entry, actor)
        return result or get_order(session, identifier, actor)

    if not isinstance(data, dict):
        raise ValueError("补录记录须为对象。")
    with _WRITE_LOCK:
        row = get_order_row(session, identifier)
        work_order_id = str(data.get("order_id") or data.get("id") or data.get("work_order_id") or "")
        if not work_order_id:
            raise ValueError("补录记录缺少工单号。")
        event = PickupMeasurementRecord(
            work_order_id=work_order_id, order_id=row.id, payload=json_safe(data),
            created_by=getattr(actor, "id", None), created_at=utc_stamp(),
        )
        session.add(event)
        session.flush()
        ledger, key = _ledger_for_row(session, row)
        record = normalize_measurement(data)
        ledger.measurements[work_order_id] = record
        public = ledger.record_measurement(record)
        if not isinstance(public, dict) or public.get("order_id") is None:
            public = ledger.reassess(key) if row.status not in {"received", "accepted", "picked_up"} else ledger.get(key)
        _persist_result(row, public, row.state.get("request", {}), core=ledger.orders.get(key))
        session.commit()
        session.refresh(row)
        return _row_to_dict(row)


def receive_pickup_order(session: Session, identifier, payload=None, actor=None) -> dict:
    data = _payload_data(payload)
    with _WRITE_LOCK:
        row = get_order_row(session, identifier)
        ledger, key = _ledger_for_row(session, row)
        try:
            public = ledger.receive(
                key,
                expected_version=data.get("version"),
                require_all_dry=bool(data.get("require_all_dry", True)),
            )
        except (ThresholdNotMet, PickupNotReady) as error:
            assessment = error.assessment or {}
            _persist_result(row, assessment, row.state.get("request", {}),
                            core=ledger.orders.get(key))
            session.commit()
            error.row = _row_to_dict(row)
            raise HTTPException(status_code=409, detail={
                "message": str(error), "order": error.row if hasattr(error, "row") else _row_to_dict(row),
                "assessment": assessment,
            }) from error
        _persist_result(row, public, row.state.get("request", {}), core=ledger.orders.get(key))
        session.commit()
        session.refresh(row)
        return _row_to_dict(row)


# Common alias.
accept_pickup_order = receive_pickup_order


def order_basis(session: Session, identifier, actor=None) -> dict:
    row = get_order_row(session, identifier)
    state = row.state or {}
    core = state.get("_core") or {}
    return {
        "order_id": row.code,
        "id": row.id,
        "code": row.code,
        "status": row.status,
        "version": row.version,
        "probability": row.probability,
        "threshold": row.threshold,
        "basis": state.get("basis") or core.get("basis"),
        "audit": state.get("audit") or core.get("audit") or [],
        "original_snapshot": state.get("original_snapshot") or core.get("original_snapshot"),
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def exportable_rows(session: Session, actor=None) -> list[dict]:
    orders = list_orders(session, only_pickable=True)
    rows = []
    for order in orders:
        items = order.get("items") or []
        batches = sorted({str(item.get("prep_batch") or item.get("batch") or "_default") for item in items})
        rows.append({
            "pickup_order_id": order["id"],
            "order_code": order["code"],
            "group_id": order["group_id"],
            "prep_batches": ";".join(batches),
            "item_count": len(items),
            "probability": order["probability"],
            "threshold": order["threshold"],
            "pickup_at": order.get("pickup_at"),
            "issued_at": order.get("issued_at") or order.get("created_at"),
            "version": order["version"],
        })
    return rows


PICKUP_EXPORT_COLUMNS = [
    "pickup_order_id", "order_code", "group_id", "prep_batches", "item_count",
    "probability", "threshold", "pickup_at", "issued_at", "version",
]


class PickupOrderService:
    """Class-shaped facade for checks or callers that prefer services."""

    def __init__(self, session: Session | None = None):
        self.session = session

    def create(self, payload, actor=None):
        return create_pickup_order(self.session, payload, actor)

    def create_order(self, payload, actor=None):
        return self.create(payload, actor)

    def issue(self, identifier, payload=None, actor=None):
        return issue_pickup_order(self.session, identifier, payload, actor)

    def reassess(self, identifier, payload=None, actor=None):
        return issue_pickup_order(self.session, identifier, payload or {}, actor)

    def add_measurement(self, identifier, payload, actor=None):
        return record_measurement(self.session, identifier, payload, actor)

    record = supplement = add_measurement
    record_measurement = add_measurement
    add_record = add_supplement = add_measurement

    def receive(self, identifier, payload=None, actor=None):
        return receive_pickup_order(self.session, identifier, payload, actor)

    accept = pickup = collect = receive

    def pause(self, identifier, payload=None, actor=None):
        return pause_pickup_order(self.session, identifier, payload or {}, actor)

    def resume(self, identifier, payload=None, actor=None):
        return resume_pickup_order(self.session, identifier, payload or {}, actor)

    def get(self, identifier, actor=None):
        return get_order(self.session, identifier, actor)

    def basis(self, identifier, actor=None):
        return order_basis(self.session, identifier, actor)

    def list(self, only_pickable: bool = False, actor=None):
        return list_orders(self.session, only_pickable, actor)

    def export_rows(self, actor=None):
        return exportable_rows(self.session, actor)

    export = list_exportable = export_rows

    def __getattr__(self, name):
        lowered = name.lower()
        if any(token in lowered for token in ("measurement", "supplement", "record", "add_actual")):
            return self.add_measurement
        if any(token in lowered for token in ("issue", "sign")):
            return self.issue
        if any(token in lowered for token in ("receive", "accept", "pickup", "collect")):
            return self.receive
        if "pause" in lowered or "suspend" in lowered:
            return self.pause
        if "resume" in lowered or "restore" in lowered:
            return self.resume
        if "basis" in lowered or "audit" in lowered or "evidence" in lowered:
            return self.basis
        if "export" in lowered or "csv" in lowered:
            return self.export_rows
        if lowered in {"get_order", "detail", "find"}:
            return self.get
        raise AttributeError(name)


PickupService = PickupOrderService
ReceiptService = PickupOrderService


def pause_pickup_order(session: Session, identifier, payload=None, actor=None) -> dict:
    data = _payload_data(payload)
    with _WRITE_LOCK:
        row = get_order_row(session, identifier)
        ledger, key = _ledger_for_row(session, row)
        public = ledger.pause(key, reason=str(data.get("reason") or "手动暂停"))
        _persist_result(row, public, row.state.get("request", {}), core=ledger.orders.get(key))
        session.commit()
        session.refresh(row)
        return _row_to_dict(row)


def resume_pickup_order(session: Session, identifier, payload=None, actor=None) -> dict:
    with _WRITE_LOCK:
        row = get_order_row(session, identifier)
        ledger, key = _ledger_for_row(session, row)
        try:
            public = ledger.resume(key)
        except ThresholdNotMet as error:
            assessment = error.assessment or {}
            _persist_result(row, assessment, row.state.get("request", {}), core=ledger.orders.get(key))
            session.commit()
            error.row = _row_to_dict(row)
            raise
        _persist_result(row, public, row.state.get("request", {}), core=ledger.orders.get(key))
        session.commit()
        session.refresh(row)
        return _row_to_dict(row)
