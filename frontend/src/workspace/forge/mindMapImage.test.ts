import { expect, it } from "vitest"
import { mindMapImage } from "./mindMapImage"

it("rejects incorrect MIME, noncanonical base64, oversized or malformed plugin output", async () => {
  for (const value of ["data:,", "blob:other", "data:image/svg+xml;base64,QQ==",
    ...["", "QQ", "QR==", "QQ== ", btoa("not PNG"), "A".repeat(23_000_000)].map(s => "data:image/png;base64," + s)]) {
    await expect(mindMapImage(value, "png")).rejects.toThrow(/格式|16 MiB/)
  }
  await expect(mindMapImage("data:image/svg+xml;base64," + btoa("<!DOCTYPE svg><svg/>"), "svg")).rejects.toThrow(/格式/)
})
