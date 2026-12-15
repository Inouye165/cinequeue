const ALLOWED_TAGS = new Set([
  "a",
  "span",
  "div",
  "p",
  "ul",
  "ol",
  "li",
  "b",
  "strong",
  "em",
  "i",
  "small",
  "sup",
  "sub",
  "br",
]);

const STRIP_WHOLE_SUBTREE_TAGS = new Set([
  "script",
  "style",
  "iframe",
  "object",
  "embed",
  "form",
  "svg",
  "math",
]);

function isSafeHttpUrl(rawHref: string): boolean {
  const trimmed = rawHref.trim();
  if (!trimmed) return false;
  try {
    const parsed = new URL(trimmed, "https://cinequeue.local");
    if (!trimmed.startsWith("http://") && !trimmed.startsWith("https://")) {
      return false;
    }
    return parsed.protocol === "http:" || parsed.protocol === "https:";
  } catch {
    return false;
  }
}

function sanitizeNode(node: Node, doc: Document): void {
  const children = Array.from(node.childNodes);
  for (const child of children) {
    if (child.nodeType === 8) {
      // Remove HTML comments
      node.removeChild(child);
      continue;
    }
    if (child.nodeType !== 1) {
      continue;
    }
    const el = child as Element;
    const tag = el.tagName.toLowerCase();

    if (STRIP_WHOLE_SUBTREE_TAGS.has(tag)) {
      node.removeChild(el);
      continue;
    }

    if (!ALLOWED_TAGS.has(tag)) {
      // Unwrap disallowed tag while keeping sanitized text/safe children
      sanitizeNode(el, doc);
      const frag = doc.createDocumentFragment();
      while (el.firstChild) {
        frag.appendChild(el.firstChild);
      }
      node.replaceChild(frag, el);
      continue;
    }

    // Strip unsafe attributes (all on* handlers, style, srcdoc, etc.)
    for (const attr of Array.from(el.attributes)) {
      const name = attr.name.toLowerCase();
      if (name === "class") {
        continue;
      }
      if (tag === "a" && name === "href" && isSafeHttpUrl(attr.value)) {
        continue;
      }
      if (tag === "a" && (name === "target" || name === "rel" || name === "aria-label")) {
        continue;
      }
      el.removeAttribute(attr.name);
    }

    if (tag === "a") {
      if (el.hasAttribute("href")) {
        el.setAttribute("target", "_blank");
        el.setAttribute("rel", "noopener noreferrer");
      } else {
        el.removeAttribute("target");
        el.removeAttribute("rel");
      }
    }

    sanitizeNode(el, doc);
  }
}

/**
 * Sanitize provider-supplied attribution HTML (citations_html / search_suggestions_html)
 * while preserving safe links, formatting, and class attributes.
 */
export function sanitizeAttributionHtml(rawHtml?: string | null): string {
  if (!rawHtml || typeof rawHtml !== "string") return "";
  const trimmed = rawHtml.trim();
  if (!trimmed) return "";

  if (typeof DOMParser !== "undefined") {
    try {
      const parser = new DOMParser();
      const doc = parser.parseFromString(`<div>${trimmed}</div>`, "text/html");
      const root = doc.body.firstElementChild;
      if (!root) return "";
      sanitizeNode(root, doc);
      return root.innerHTML.trim();
    } catch {
      // Fall through to safe text stripping
    }
  }

  return trimmed
    .replace(/<script[\s\S]*?>[\s\S]*?<\/script>/gi, "")
    .replace(/<style[\s\S]*?>[\s\S]*?<\/style>/gi, "")
    .replace(/\son\w+\s*=\s*(['"]).*?\1/gi, "");
}
