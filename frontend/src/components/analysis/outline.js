const escapeText = text => text.replace(/[&<>"']/g, x => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
})[x])

export function outline(markdown) {
  const headings = []
  for (const line of markdown.split(/\r?\n/)) {
    const match = /^(#{1,4}) +(\S.*)$/.exec(line.trim())
    if (match) headings.push({ depth: match[1].length, text: match[2].slice(0, 210) })
    if (headings.length >= 36) break
  }
  if (!headings.length) return null
  const node = text => ({ content: escapeText(text), children: [] })
  const title = headings[0].depth === 1 ? headings.shift().text : '视频导图'
  const root = node(title)
  const stack = [{ level: 0, node: root }]
  for (const { depth, text } of headings) {
    while (stack.length > 1 && stack.at(-1).level >= depth) stack.pop()
    const value = node(text)
    stack.at(-1).node.children.push(value)
    stack.push({ level: depth, node: value })
  }
  return root
}
