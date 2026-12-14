import type { Locator } from "@playwright/test"

export async function citationButton(container: Locator, name: RegExp) {
  const button = container.getByRole("button", { name, includeHidden: true }).first()
  await button.waitFor({ state: "attached" })
  if (!(await button.isVisible())) {
    const group = button.locator("xpath=ancestor::details[contains(@class, 'sn-answer-citations')][1]")
    await group.locator(":scope > summary").click()
  }
  return button
}

export function citationForEvidence(body: Record<string, unknown>, excerpt: string): string | undefined {
  const messages = body.messages as Array<{ content?: string }> | undefined
  const evidence = (messages?.at(-1)?.content ?? "").split(/\n\[(S\d+)\]\r?\n/)
  for (let index = 1; index + 1 < evidence.length; index += 2) {
    if (evidence[index + 1].normalize("NFKC").replace(/\s/g, "").includes(excerpt)) {
      return evidence[index]
    }
  }
  return undefined
}
