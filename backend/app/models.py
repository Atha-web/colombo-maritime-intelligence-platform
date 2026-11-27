"""ORM models. Every operational value keeps its source and timestamps (PRD: data provenance first)."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base, UTCDateTime


class Vessel(Base):
    __tablename__ = "vessels"

    id: Mapped[int] = mapped_column(primary_key=True)
    imo: Mapped[str | None] = mapped_column(String(7), index=True)
    mmsi: Mapped[str] = mapped_column(String(9), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120), default="UNKNOWN")
    name_norm: Mapped[str] = mapped_column(String(120), default="", index=True)
    callsign: Mapped[str | None] = mapped_column(String(16))
    ship_type: Mapped[int | None] = mapped_column(Integer)  # AIS ship & cargo type code
    category: Mapped[str] = mapped_column(String(24), default="unknown")  # cargo|tanker|passenger|other|unknown
    is_commercial: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    length_m: Mapped[float | None] = mapped_column(Float)
    beam_m: Mapped[float | None] = mapped_column(Float)
    draught_m: Mapped[float | None] = mapped_column(Float)

    # Voyage (AIS static/voyage message). Free-text destination is an unverified report.
    destination: Mapped[str | None] = mapped_column(String(64))
    reported_eta: Mapped[datetime | None] = mapped_column(UTCDateTime)
    colombo_bound: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    colombo_bound_basis: Mapped[str | None] = mapped_column(String(120))
    # Sri Lankan port named in the AIS destination (Colombo, Galle, ...). Wider than colombo_bound; used for map visibility.
    lk_port: Mapped[str | None] = mapped_column(String(24), index=True)

    # Latest accepted position (denormalised for fast map queries).
    lat: Mapped[float | None] = mapped_column(Float)
    lon: Mapped[float | None] = mapped_column(Float)
    sog: Mapped[float | None] = mapped_column(Float)
    cog: Mapped[float | None] = mapped_column(Float)
    heading: Mapped[int | None] = mapped_column(Integer)
    nav_status: Mapped[int | None] = mapped_column(Integer)
    position_at: Mapped[datetime | None] = mapped_column(UTCDateTime, index=True)  # observed
    position_received_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    position_source: Mapped[str | None] = mapped_column(String(40))

    created_at: Mapped[datetime] = mapped_column(UTCDateTime)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime)

    port_calls: Mapped[list[PortCall]] = relationship(back_populates="vessel", cascade="all, delete-orphan")


class Position(Base):
    __tablename__ = "positions"
    __table_args__ = (
        UniqueConstraint("vessel_id", "observed_at", name="uq_position_vessel_time"),
        Index("ix_positions_vessel_time", "vessel_id", "observed_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    vessel_id: Mapped[int] = mapped_column(ForeignKey("vessels.id", ondelete="CASCADE"))
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    sog: Mapped[float | None] = mapped_column(Float)
    cog: Mapped[float | None] = mapped_column(Float)
    heading: Mapped[int | None] = mapped_column(Integer)
    nav_status: Mapped[int | None] = mapped_column(Integer)
    observed_at: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    received_at: Mapped[datetime] = mapped_column(UTCDateTime)
    source: Mapped[str] = mapped_column(String(40))


class PortCall(Base):
    """One visit of a vessel to Colombo. Reported, predicted and actual times are kept separately."""

    __tablename__ = "port_calls"
    __table_args__ = (Index("ix_port_calls_status", "status"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    vessel_id: Mapped[int] = mapped_column(ForeignKey("vessels.id", ondelete="CASCADE"), index=True)
    port_unlocode: Mapped[str] = mapped_column(String(8), default="LKCMB")
    # expected -> approaching -> anchorage -> berthed -> departing -> departed (or cancelled)
    status: Mapped[str] = mapped_column(String(16), default="expected")

    eta_reported: Mapped[datetime | None] = mapped_column(UTCDateTime)  # AIS / schedule, never overwritten
    eta_predicted: Mapped[datetime | None] = mapped_column(UTCDateTime)
    eta_lower: Mapped[datetime | None] = mapped_column(UTCDateTime)
    eta_upper: Mapped[datetime | None] = mapped_column(UTCDateTime)

    # Experimental ML arrival estimate, kept apart from the formula's; the note says why it is empty.
    ml_eta_predicted: Mapped[datetime | None] = mapped_column(UTCDateTime)
    ml_eta_lower: Mapped[datetime | None] = mapped_column(UTCDateTime)
    ml_eta_upper: Mapped[datetime | None] = mapped_column(UTCDateTime)
    ml_eta_note: Mapped[str | None] = mapped_column(Text)

    arrival_actual: Mapped[datetime | None] = mapped_column(UTCDateTime)  # entered approach zone (inferred)
    anchorage_entry_actual: Mapped[datetime | None] = mapped_column(UTCDateTime)
    berth_time_scheduled: Mapped[datetime | None] = mapped_column(UTCDateTime)  # official/schedule berthing time, never overwritten
    berth_time_predicted: Mapped[datetime | None] = mapped_column(UTCDateTime)
    berth_time_lower: Mapped[datetime | None] = mapped_column(UTCDateTime)
    berth_time_upper: Mapped[datetime | None] = mapped_column(UTCDateTime)
    berth_time_actual: Mapped[datetime | None] = mapped_column(UTCDateTime)
    departure_predicted: Mapped[datetime | None] = mapped_column(UTCDateTime)
    departure_lower: Mapped[datetime | None] = mapped_column(UTCDateTime)
    departure_upper: Mapped[datetime | None] = mapped_column(UTCDateTime)
    departure_actual: Mapped[datetime | None] = mapped_column(UTCDateTime)
    port_exit_actual: Mapped[datetime | None] = mapped_column(UTCDateTime)

    stationary_since: Mapped[datetime | None] = mapped_column(UTCDateTime)  # working state for inference
    terminal_name: Mapped[str | None] = mapped_column(String(120))
    berth_code: Mapped[str | None] = mapped_column(String(60))
    source: Mapped[str | None] = mapped_column(String(60))  # who opened the call
    source_reference: Mapped[str | None] = mapped_column(String(160))
    official: Mapped[bool] = mapped_column(Boolean, default=False)  # True when from an authorised schedule
    sheet_at_berth_at: Mapped[datetime | None] = mapped_column(UTCDateTime)  # when a sheet last listed it AT BERTH
    off_sheet: Mapped[bool | None] = mapped_column(Boolean)  # True once its schedule sheet stops listing it
    prediction_method: Mapped[str | None] = mapped_column(Text)
    confidence: Mapped[str | None] = mapped_column(String(12))  # low | medium | high
    opened_at: Mapped[datetime] = mapped_column(UTCDateTime)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime)
    closed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    vessel: Mapped[Vessel] = relationship(back_populates="port_calls")
    events: Mapped[list[PortEvent]] = relationship(
        back_populates="port_call", cascade="all, delete-orphan", order_by="PortEvent.event_at"
    )


class PortEvent(Base):
    __tablename__ = "port_events"
    __table_args__ = (UniqueConstraint("port_call_id", "event_type", name="uq_event_per_call"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    port_call_id: Mapped[int] = mapped_column(ForeignKey("port_calls.id", ondelete="CASCADE"), index=True)
    event_type: Mapped[str] = mapped_column(String(40))  # port_approach|anchorage_arrival|berthed|last_line|port_exit
    event_at: Mapped[datetime] = mapped_column(UTCDateTime)
    ingested_at: Mapped[datetime] = mapped_column(UTCDateTime)
    source: Mapped[str] = mapped_column(String(60))
    inferred: Mapped[bool] = mapped_column(Boolean, default=True)
    confidence: Mapped[str] = mapped_column(String(12), default="medium")
    detail: Mapped[str | None] = mapped_column(Text)

    port_call: Mapped[PortCall] = relationship(back_populates="events")


class Prediction(Base):
    """Snapshot of every material prediction, so accuracy can be evaluated once outcomes are known."""

    __tablename__ = "predictions"
    __table_args__ = (Index("ix_predictions_call_kind", "port_call_id", "kind", "generated_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    port_call_id: Mapped[int] = mapped_column(ForeignKey("port_calls.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(12))  # eta | berth | departure
    generated_at: Mapped[datetime] = mapped_column(UTCDateTime)
    predicted_for: Mapped[datetime] = mapped_column(UTCDateTime)
    lower: Mapped[datetime | None] = mapped_column(UTCDateTime)
    upper: Mapped[datetime | None] = mapped_column(UTCDateTime)
    method: Mapped[str] = mapped_column(String(80))
    inputs: Mapped[str | None] = mapped_column(Text)  # JSON


class DataSource(Base):
    __tablename__ = "data_sources"

    name: Mapped[str] = mapped_column(String(60), primary_key=True)
    kind: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(20), default="not_configured")
    last_success_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_error_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_error: Mapped[str | None] = mapped_column(Text)
    last_record_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    records_received: Mapped[int] = mapped_column(Integer, default=0)
    records_rejected: Mapped[int] = mapped_column(Integer, default=0)
    reject_reasons: Mapped[str | None] = mapped_column(Text)  # JSON {reason: count}, cumulative
    quota_period: Mapped[str | None] = mapped_column(String(7))  # 'YYYY-MM' the quota_used counter belongs to
    quota_used: Mapped[int | None] = mapped_column(Integer)      # API calls spent this period (metered providers)
    last_poll_at: Mapped[datetime | None] = mapped_column(UTCDateTime)  # last metered call, successful or not
    updated_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class ScheduledCall(Base):
    """A ship on the SLPA berthing programme that AIS has not reported yet.

    Shown as "awaiting AIS" so scheduled traffic is visible even where AIS coverage is missing. As soon as a vessel with
    the same name is seen on AIS it is promoted to a normal PortCall (see app/services/slpa.py: promote_scheduled).
    """

    __tablename__ = "scheduled_calls"

    id: Mapped[int] = mapped_column(primary_key=True)
    vessel_name: Mapped[str] = mapped_column(String(120))
    name_norm: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    eta: Mapped[datetime | None] = mapped_column(UTCDateTime)
    etb: Mapped[datetime | None] = mapped_column(UTCDateTime)
    berth_code: Mapped[str | None] = mapped_column(String(60))
    service: Mapped[str | None] = mapped_column(String(80))
    source: Mapped[str] = mapped_column(String(60))
    source_reference: Mapped[str | None] = mapped_column(String(160))
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime)

