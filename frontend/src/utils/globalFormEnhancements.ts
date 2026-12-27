import { useEffect } from "react";

const DATE_INPUT_TYPES = new Set(["date", "datetime-local", "month", "week", "time"]);
const CACHEABLE_INPUT_TYPES = new Set(["", "text", "search", "url", "tel", "email", "number"]);
const MAX_CACHED_FIELDS = 120;
const MAX_VALUE_LEN = 12000;

function storageKeyForUser(userId: string): string {
  return `acq_input_draft_cache_v1:${userId}`;
}

type DraftMap = Record<string, { v: string; t: number }>;

function readDraftMap(userId: string): DraftMap {
  if (!userId) return {};
  try {
    const raw = window.localStorage.getItem(storageKeyForUser(userId));
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? (parsed as DraftMap) : {};
  } catch {
    return {};
  }
}

function writeDraftMap(userId: string, map: DraftMap): void {
  if (!userId) return;
  try {
    const entries = Object.entries(map);
    if (entries.length > MAX_CACHED_FIELDS) {
      entries.sort((a, b) => (b[1]?.t || 0) - (a[1]?.t || 0));
      const trimmed: DraftMap = {};
      for (const [k, val] of entries.slice(0, MAX_CACHED_FIELDS)) {
        trimmed[k] = val;
      }
      window.localStorage.setItem(storageKeyForUser(userId), JSON.stringify(trimmed));
      return;
    }
    window.localStorage.setItem(storageKeyForUser(userId), JSON.stringify(map));
  } catch {
    // ignore quota errors
  }
}

function isCacheableField(el: Element | null): el is HTMLInputElement | HTMLTextAreaElement {
  if (!el) return false;
  if (el.closest('[data-no-draft-cache="true"]')) return false;
  if (el instanceof HTMLTextAreaElement) {
    return !el.disabled && !el.readOnly;
  }
  if (el instanceof HTMLInputElement) {
    const type = (el.getAttribute("type") || "text").toLowerCase();
    if (!CACHEABLE_INPUT_TYPES.has(type)) return false;
    if (el.disabled || el.readOnly) return false;
    if (el.autocomplete === "current-password" || el.autocomplete === "new-password") return false;
    const nameHint = `${el.name} ${el.id}`.toLowerCase();
    if (nameHint.includes("password") || nameHint.includes("secret") || nameHint.includes("token")) {
      return false;
    }
    return true;
  }
  return false;
}

function computeFieldKey(el: HTMLInputElement | HTMLTextAreaElement, pageKey: string): string | null {
  const modal = el.closest('[role="dialog"]');
  const scopeLabel = modal?.getAttribute("aria-label")?.slice(0, 32) || "page";
  const labelEl = el.closest("label");
  const labelSpan = labelEl?.querySelector("span, .field-label")?.textContent?.trim().slice(0, 32) || "";
  const rawIdentity =
    el.id ||
    el.name ||
    el.getAttribute("aria-label") ||
    labelSpan ||
    el.placeholder?.slice(0, 36) ||
    "";
  const cleanId = rawIdentity.trim();
  if (!cleanId) return null;
  return `${pageKey}::${scopeLabel}::${el.tagName.toLowerCase()}::${cleanId}`;
}

function setNativeControlValue(el: HTMLInputElement | HTMLTextAreaElement, value: string): void {
  const proto =
    el instanceof HTMLTextAreaElement
      ? window.HTMLTextAreaElement.prototype
      : window.HTMLInputElement.prototype;
  const descriptor = Object.getOwnPropertyDescriptor(proto, "value");
  if (descriptor?.set) {
    descriptor.set.call(el, value);
  } else {
    el.value = value;
  }
  el.dispatchEvent(new Event("input", { bubbles: true }));
}

/**
 * Item 9: Clicking anywhere inside any date / time input immediately pops open the native picker.
 */
export function useGlobalDatePickerAutoOpen(): void {
  useEffect(() => {
    const onClick = (event: MouseEvent) => {
      const target = event.target;
      if (!(target instanceof HTMLInputElement)) return;
      const inputType = (target.getAttribute("type") || "").toLowerCase();
      if (!DATE_INPUT_TYPES.has(inputType)) return;
      if (target.disabled || target.readOnly) return;
      const pickerEl = target as HTMLInputElement & { showPicker?: () => void };
      if (typeof pickerEl.showPicker === "function") {
        try {
          pickerEl.showPicker();
        } catch {
          // showPicker may throw if already open or unsupported in headless test browsers
        }
      }
    };
    document.addEventListener("click", onClick, true);
    return () => document.removeEventListener("click", onClick, true);
  }, []);
}

/**
 * Item 12: Automatic client-side local draft caching across page switches & reloads.
 */
export function useGlobalInputDraftCache(userId: string, pageKey: string): void {
  useEffect(() => {
    if (!userId) return;
    const restoredSet = new WeakSet<HTMLElement>();
    let restoringNow = false;

    const restoreWithin = (root: ParentNode) => {
      const map = readDraftMap(userId);
      if (!Object.keys(map).length) return;
      const controls = root.querySelectorAll("input, textarea");
      restoringNow = true;
      try {
        controls.forEach((node) => {
          if (!isCacheableField(node)) return;
          if (restoredSet.has(node)) return;
          restoredSet.add(node);
          // Never overwrite controls already pre-populated with server record values
          if (node.value && node.value.trim().length > 0) return;
          const key = computeFieldKey(node, pageKey);
          if (!key) return;
          const entry = map[key];
          if (entry && typeof entry.v === "string" && entry.v.length > 0) {
            setNativeControlValue(node, entry.v);
          }
        });
      } finally {
        restoringNow = false;
      }
    };

    const onInput = (event: Event) => {
      if (restoringNow) return;
      const target = event.target instanceof Element ? event.target : null;
      if (!isCacheableField(target)) return;
      restoredSet.add(target);
      const key = computeFieldKey(target, pageKey);
      if (!key) return;
      const map = readDraftMap(userId);
      const val = target.value;
      if (!val) {
        if (key in map) {
          delete map[key];
          writeDraftMap(userId, map);
        }
        return;
      }
      map[key] = { v: val.slice(0, MAX_VALUE_LEN), t: Date.now() };
      writeDraftMap(userId, map);
    };

    const onSubmit = (event: SubmitEvent) => {
      const form = event.target;
      if (!(form instanceof HTMLFormElement)) return;
      const keysToClear: string[] = [];
      form.querySelectorAll("input, textarea").forEach((node) => {
        if (!isCacheableField(node)) return;
        const k = computeFieldKey(node, pageKey);
        if (k) keysToClear.push(k);
      });
      if (!keysToClear.length) return;
      window.setTimeout(() => {
        // Clear cached draft once submitted if form closed or had no validation alert
        const hasAlert = form.isConnected && Boolean(form.querySelector('[role="alert"], .error-text'));
        if (hasAlert) return;
        const map = readDraftMap(userId);
        let changed = false;
        for (const k of keysToClear) {
          if (k in map) {
            delete map[k];
            changed = true;
          }
        }
        if (changed) writeDraftMap(userId, map);
      }, 650);
    };

    const initTimer = window.setTimeout(() => restoreWithin(document), 60);
    let mutTimer: number | undefined;
    const observer = new MutationObserver((mutations) => {
      const hasAdded = mutations.some((m) => m.addedNodes.length > 0);
      if (!hasAdded) return;
      window.clearTimeout(mutTimer);
      mutTimer = window.setTimeout(() => restoreWithin(document), 80);
    });
    observer.observe(document.body, { childList: true, subtree: true });

    document.addEventListener("input", onInput, true);
    document.addEventListener("submit", onSubmit, true);

    return () => {
      window.clearTimeout(initTimer);
      window.clearTimeout(mutTimer);
      observer.disconnect();
      document.removeEventListener("input", onInput, true);
      document.removeEventListener("submit", onSubmit, true);
    };
  }, [userId, pageKey]);
}
