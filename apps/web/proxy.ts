import { NextResponse, type NextRequest } from "next/server";
import { contentSecurityPolicy } from "@/lib/csp";
import { storageOriginSet } from "@/lib/proxy";

/** Every page gets the policy and its nonce (lib/csp.ts). */
export function proxy(request: NextRequest) {
  const nonce = Buffer.from(crypto.randomUUID()).toString("base64");
  let storage: string[] = [];
  try {storage = [...storageOriginSet(process.env.STUDIO_STORAGE_PUBLIC_ORIGINS)];} catch {storage = [];}
  const cloud = process.env.STUDIO_DEPLOYMENT_MODE === "cloud";
  const policy = contentSecurityPolicy(nonce, {
    storage, captcha: Boolean(process.env.STUDIO_TURNSTILE_SITE_KEY), development: process.env.NODE_ENV === "development",
    https: cloud,
  });
  const requestHeaders = new Headers(request.headers);
  requestHeaders.set("x-nonce", nonce);
  requestHeaders.set("Content-Security-Policy", policy);
  const response = NextResponse.next({request: {headers: requestHeaders}});
  response.headers.set("Content-Security-Policy", policy);
  response.headers.set("Cross-Origin-Opener-Policy", "same-origin");
  // Cloud mode is HTTPS only (docs/CLOUD_MODE.md); a local installation on http never sends HSTS.
  if (cloud) response.headers.set("Strict-Transport-Security", "max-age=31536000; includeSubDomains");
  return response;
}

export const config = {
  matcher: [{
    source: "/((?!api|_next/static|_next/image|favicon.ico).*)",
    missing: [{type: "header", key: "next-router-prefetch"}, {type: "header", key: "purpose", value: "prefetch"}],
  }],
};
