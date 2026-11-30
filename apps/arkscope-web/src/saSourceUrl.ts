/** Only explicit public web links may leave the desktop reader. */
export function saSourceUrl(value: unknown): string | null {
  if (typeof value !== "string") return null;
  try {
    const u = new URL(value);
    return /^https?:$/.test(u.protocol) && !u.username && !u.password && !u.port
      && /^[a-z\d.-]+\.[a-z]{2,63}$/i.test(u.hostname)
      && !/\.(?:localhost|local|internal)$/i.test(u.hostname) ? u.href : null;
  } catch { return null; }
}

/** Relative paths in a captured SA source belong to SA, not to the local sidecar. */
export function saOriginalUrl(value: unknown): string | null {
  if (typeof value === "string" && /^\/(?!\/)/.test(value) && !/[\\\x00-\x1f\x7f]/.test(value)) {
    const url = new URL(value, "https://seekingalpha.com/");
    return url.origin === "https://seekingalpha.com" ? url.href : null;
  }
  return saSourceUrl(value);
}
