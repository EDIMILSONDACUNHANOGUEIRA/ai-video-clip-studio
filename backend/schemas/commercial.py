"""Only configured plan ids and opaque command ids cross the payment boundary."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class CheckoutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    plan: Literal["pro", "studio"]
    command_id: UUID
    promotion_id: str | None = Field(default=None, pattern=r"^promo_[A-Za-z0-9]{1,90}$")


class BillingCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    command_id: UUID
