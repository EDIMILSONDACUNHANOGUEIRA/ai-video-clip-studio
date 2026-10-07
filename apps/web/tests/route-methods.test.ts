// @vitest-environment node
import {expect, it} from "vitest";

import * as route from "../app/api/backend/[...path]/route";
import {proxiedMethods} from "../lib/proxy";

it("exports a Next.js handler for every method the proxy allowlist accepts", () => {
  // A missing export answers 405 before the allowlist runs (the brand kit PUT did exactly that).
  expect(proxiedMethods).toEqual(expect.arrayContaining(["DELETE", "GET", "HEAD", "PATCH", "POST", "PUT"]));
  for (const method of proxiedMethods) expect(typeof (route as Record<string, unknown>)[method], method).toBe("function");
});
