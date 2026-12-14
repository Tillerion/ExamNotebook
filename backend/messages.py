"""Phase 0 message contract. Preserve the source scope and limit renderer inputs."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Parameters(Contract):
    demand_intercept: Annotated[int, Field(ge=0, le=160)]
    demand_slope: Annotated[float, Field(ge=0.5, le=8)]
    supply_intercept: Annotated[int, Field(ge=0, le=160)]
    supply_slope: Annotated[float, Field(ge=0.5, le=8)]


class Markdown(Contract):
    type: Literal["markdown"]
    content: Annotated[str, Field(min_length=1, max_length=4000)]


class Formula(Contract):
    type: Literal["latex"]
    content: Annotated[str, Field(min_length=1, max_length=512)]


class Interactive(Contract):
    type: Literal["interactive"]
    component: Literal["supply_demand"]
    params: Parameters


Block = Annotated[Markdown | Formula | Interactive, Field(discriminator="type")]


class Message(Contract):
    schema_version: Literal[1]
    blocks: Annotated[list[Block], Field(min_length=1, max_length=6)]
    citation_ids: Annotated[
        list[str], Field(max_length=0)
    ]  # No source retrieval in this probe.


class ProbeAnswer(Contract):
    """Small wire schema; use full renderer constraints when converting the answer."""

    explanation: str
    formula: str

    def message(self):
        return Message(
            schema_version=1,
            blocks=[
                Interactive(
                    type="interactive",
                    component="supply_demand",
                    params=default_params(),
                ),
                Markdown(type="markdown", content=self.explanation),
                Formula(type="latex", content=self.formula),
            ],
            citation_ids=[],
        )


def default_params():
    return Parameters(
        demand_intercept=100, demand_slope=2, supply_intercept=20, supply_slope=2
    )


def equilibrium(params):
    """Given Qd=a-bP and Qs=c+dP, return the positive interior intersection."""
    a, b = params.demand_intercept, params.demand_slope
    c, d = params.supply_intercept, params.supply_slope
    price = (a - c) / (b + d)
    quantity = c + d * price
    return (price, quantity) if price > 0 and quantity > 0 else None
