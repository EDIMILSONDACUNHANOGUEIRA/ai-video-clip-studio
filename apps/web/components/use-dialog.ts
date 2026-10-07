"use client";
import { useEffect, useRef, type KeyboardEvent } from "react";

export function useDialog(onClose: () => void) {
  const ref = useRef<HTMLElement>(null);
  const close = useRef(onClose); close.current = onClose;
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    const overflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    ref.current?.focus();
    return () => {document.body.style.overflow = overflow; if (previous?.isConnected) previous.focus();};
  }, []);
  function onKeyDown(event: KeyboardEvent<HTMLElement>) {
    if (event.key === "Escape") {event.preventDefault(); close.current(); return;}
    if (event.key !== "Tab") return;
    const focusable = Array.from(ref.current?.querySelectorAll<HTMLElement>("button:not(:disabled), a[href], input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex='0']") || []);
    const first = focusable[0], last = focusable.at(-1);
    if (!first || !last) {event.preventDefault(); return;}
    if (event.shiftKey && (document.activeElement === first || document.activeElement === ref.current)) {event.preventDefault(); last.focus();}
    else if (!event.shiftKey && (document.activeElement === last || document.activeElement === ref.current)) {event.preventDefault(); first.focus();}
  }
  return {ref, onKeyDown, tabIndex: -1};
}
