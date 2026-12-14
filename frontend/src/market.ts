export type Parameters = {
  demand_intercept: number
  demand_slope: number
  supply_intercept: number
  supply_slope: number
}

export function equilibrium(p: Parameters) {
  const price =
    (p.demand_intercept - p.supply_intercept) /
    (p.demand_slope + p.supply_slope)
  const quantity = p.supply_intercept + p.supply_slope * price
  return price > 0 && quantity > 0 ? { price, quantity } : null
}

export const number = (v: number) => Number(v.toFixed(2)).toString()
