from sqlalchemy import JSON, Float, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from src.config.database import Base


class PickupOrder(Base):
    """Issued pickup/receipt order and its auditable decision state."""

    __tablename__ = 'pickup_orders'

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    group_id: Mapped[str] = mapped_column(String(80), index=True)
    status: Mapped[str] = mapped_column(String(32), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    threshold: Mapped[float] = mapped_column(Float)
    probability: Mapped[float] = mapped_column(Float, default=0.0)
    pickup_at: Mapped[str | None] = mapped_column(String(80), nullable=True)
    state: Mapped[dict] = mapped_column(JSON)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[str] = mapped_column(String(40))
    updated_at: Mapped[str] = mapped_column(String(40))
    received_at: Mapped[str | None] = mapped_column(String(40), nullable=True)


class PickupMeasurementRecord(Base):
    """Durable supplementary measurement event."""

    __tablename__ = 'pickup_measurement_records'

    id: Mapped[int] = mapped_column(primary_key=True)
    work_order_id: Mapped[str] = mapped_column(String(64), index=True)
    order_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    payload: Mapped[dict] = mapped_column(JSON)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[str] = mapped_column(String(40))
