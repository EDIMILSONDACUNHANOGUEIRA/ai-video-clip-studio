/** Content Security Policy with a fresh nonce for every page (docs/SECURITY.md; Next.js applies the
 * nonce to its own scripts). No inline script runs without it, nothing can frame the site, and media
 * comes only from this site or the configured object storage. Turnstile, when configured, is the only
 * other origin. */
export function contentSecurityPolicy(nonce: string, options: {storage: string[]; captcha: boolean; development: boolean; https: boolean}) {
  const storage = options.storage.join(" ");
  const captcha = options.captcha ? " https://challenges.cloudflare.com" : "";
  return [
    "default-src 'self'",
    `script-src 'self' 'nonce-${nonce}' 'strict-dynamic'${captcha}${options.development ? " 'unsafe-eval'" : ""}`,
    "style-src 'self' 'unsafe-inline'",
    `img-src 'self' blob: data: ${storage}`.trim(),
    `media-src 'self' blob: ${storage}`.trim(),
    "font-src 'self' data:",
    `connect-src 'self' ${storage}`.trim(),
    `frame-src${captcha || " 'none'"}`,
    "worker-src 'self' blob:",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
    ...(options.https ? ["upgrade-insecure-requests"] : []),
  ].join("; ");
}
