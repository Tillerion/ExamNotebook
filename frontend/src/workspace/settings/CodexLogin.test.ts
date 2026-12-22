import { expect, test } from "vitest"
import { officialLogin } from "./CodexLogin"

test("only opens the exact official HTTPS authorization endpoint", () => {
  const valid = "https://auth.openai.com/api/accounts/authorize?response_type=code"
  expect(officialLogin(valid)).toBe(valid)
  for (const invalid of [null, valid.replace("https:", "http:"), valid + "#fragment",
    valid.replace(".com", ".com.evil.invalid"), valid.replace(".com", ".com@evil.invalid"),
    valid.replace(".com", ".com:8080"), valid.replace("authorize?", "authorize/other?"),
    valid.replace("accounts", "accounts/..")]) {
    expect(officialLogin(invalid)).toBeNull()
  }
})
