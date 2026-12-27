import { parser } from "@lezer/markdown"

const managedImage = /^\/api\/v1\/notebooks\/([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})\/note-assets\/[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\/content$/

type Span = { from: number; to: number }

// Only destinations of images, including their first matching reference definition.
// Never replace occurrences in prose, example code, titles or ordinary links.
function imageDestinations(markdown: string) {
  const images: Span[] = []
  const references = new Set<string>()
  const definitions = new Map<string, Span>()
  const label = (span: Span) => markdown.slice(span.from + 1, span.to - 1)
    .trim().replace(/[ \t\r\n]+/g, " ").toLowerCase().toUpperCase()
  parser.parse(markdown).iterate({
    enter(node) {
      if (node.name !== "Image" && node.name !== "LinkReference") return
      const url = node.node.getChild("URL")
      const ref = node.node.getChild("LinkLabel")
      if (node.name === "LinkReference") {
        if (ref && url && !definitions.has(label(ref))) definitions.set(label(ref), url)
      } else if (url) {
        images.push(url)
      } else if (node.node.getChildren("LinkMark").length === 2) {
        // ![name] and ![name][] both refer to [name].
        const implicit = { from: node.from + 1, to: ref?.from ?? node.to }
        references.add(label(ref && ref.to > ref.from + 2 ? ref : implicit))
      }
      return false
    },
  })
  for (const name of references) {
    const url = definitions.get(name)
    if (url) images.push(url)
  }
  return images.sort((a, b) => a.from - b.from)
}

export function matchesSavedMarkdown(course: string, draft: string, saved: string, rewrites: unknown) {
  if (rewrites === undefined) return saved === draft
  if (!Array.isArray(rewrites) || typeof saved !== "string" || saved.length !== draft.length) return false
  if (!rewrites.length) return saved === draft

  // The server attests to the copies on this PATCH. Reconstruct the entire result
  // from the sent text, never from a diff inferred from the returned Markdown.
  const copies = new Map<string, string>()
  const targets = new Set<string>()
  for (const pair of rewrites) {
    const { from, to } = pair ?? {}
    if (typeof from !== "string" || typeof to !== "string" ||
        managedImage.exec(from)?.[1] !== course || managedImage.exec(to)?.[1] !== course ||
        copies.has(from) || targets.has(to)) return false
    copies.set(from, to)
    targets.add(to)
  }
  const used = new Set<string>()
  let offset = 0
  const parts: string[] = []
  for (const span of imageDestinations(draft)) {
    const angled = draft[span.from] === "<" && draft[span.to - 1] === ">"
    const start = span.from + Number(angled)
    const end = span.to - Number(angled)
    const url = draft.slice(start, end)
    if (targets.has(url)) return false
    const target = copies.get(url)
    if (!target) continue
    used.add(url)
    parts.push(draft.slice(offset, start), target)
    offset = end
  }
  parts.push(draft.slice(offset))
  return used.size === copies.size && parts.join("") === saved
}
