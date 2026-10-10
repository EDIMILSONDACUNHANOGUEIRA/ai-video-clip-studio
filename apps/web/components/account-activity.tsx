"use client";

import {useEffect} from "react";
import {api} from "@/lib/api";

/** Account activity is operational, not advertising analytics. It has no player state or timer. */
export function AccountActivity({accountId}: {accountId: string}) {
  useEffect(() => {
    const controller = new AbortController();
    let last = -Infinity, sending = false;
    const record = () => {
      const now = Date.now();
      if (document.visibilityState !== "visible" || sending || now - last < 300_000) return;
      sending = true;
      void api("/v1/account/activity", {method: "POST", signal: controller.signal})
        .then(() => {last = now;})
        .catch(() => {last = now;}) // Retry only after the same bounded interval; no request storm.
        .finally(() => {sending = false;});
    };
    record();
    document.addEventListener("pointerdown", record, {passive: true});
    document.addEventListener("keydown", record);
    document.addEventListener("visibilitychange", record);
    return () => {
      controller.abort();
      document.removeEventListener("pointerdown", record);
      document.removeEventListener("keydown", record);
      document.removeEventListener("visibilitychange", record);
    };
  }, [accountId]);
  return null;
}
