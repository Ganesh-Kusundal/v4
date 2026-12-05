"""Pydantic request models for the gateway REST and WebSocket surfaces."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


class HistoryRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    instrument_id: str
    timeframe: str = "1m"
    from_: str | None = Field(default=None, alias="from")
    to: str | None = None
    fill_gaps: bool | None = None
    #: The batch has no instrument of its own to route, so each request names its
    #: own broker; ``HistoryService.batch`` reads this and refuses a pin that cannot
    #: serve the id as that item's error envelope.
    broker: str | None = None


class HistoryBatchRequest(BaseModel):
    requests: list[HistoryRequest] = Field(min_length=1, max_length=200)
    fill_gaps: bool = False


class QuotesRequest(BaseModel):
    instruments: list[str] = Field(min_length=1, max_length=500)


class SubscribeMessage(BaseModel):
    op: Literal["subscribe"]
    # Cap mirrors QuotesRequest.instruments above (500): one message must
    # not demand unbounded per-connection subscription state (Task 13).
    instruments: list[str] = Field(min_length=1, max_length=500)
    mode: Literal["quote", "depth", "option_greeks", "bars"] = "quote"
    levels: int = Field(default=5, ge=1, le=30)
    timeframe: str = "1m"


class UnsubscribeMessage(BaseModel):
    op: Literal["unsubscribe"]
    subscription_id: str | None = None
    instruments: list[str] | None = Field(default=None, max_length=500)


class PingMessage(BaseModel):
    op: Literal["ping"]


class StatusMessage(BaseModel):
    op: Literal["status"]


ClientMessage = Annotated[
    SubscribeMessage | UnsubscribeMessage | PingMessage | StatusMessage,
    Field(discriminator="op"),
]
