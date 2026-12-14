import { expect, test } from "vitest"
import { equilibrium } from "./market"

test.each([
  [100, 20, 20, 60],
  [120, 20, 25, 70],
  [20, 20, null, null],
  [10, 20, null, null],
])("intercepts %s and %s", (a, c, price, quantity) => {
  const result = equilibrium({
    demand_intercept: a!,
    supply_intercept: c!,
    demand_slope: 2,
    supply_slope: 2,
  })
  expect(result).toEqual(price === null ? null : { price, quantity })
})
