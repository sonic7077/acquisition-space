/**
 * System-wide tactile button click feedback & automatic in-flight API busy indicator.
 *
 * 1. Every non-disabled `<button>` receives an instant click-ring animation (`.btn-clicked`)
 *    and tactile press effect so no click ever feels unresponsive.
 * 2. When an API request is triggered immediately after a button click or form submit,
 *    the originating button automatically displays `[data-btn-busy="true"]` (inline spinner
 *    if it does not already render one + shimmer + double-click guard) until all triggered
 *    requests settle.
 */

interface TrackedInteraction {
  button: HTMLButtonElement;
  at: number;
}

const INTERACTION_WINDOW_MS = 320;
const MIN_BUSY_VISIBLE_MS = 220;
const MAX_BUSY_SAFETY_MS = 35_000;

// Background polling / fire-and-forget maintenance routes should never attach busy spinners to clicked buttons.
const BACKGROUND_POLL_RE =
  /^\/(notifications|ops\/nodes|ops\/messages\/heartbeat|auth\/me|drafts\/sensitive-words\/refresh)(\?|$)/;

// Pure navigation, tab, filter, and tree-selection buttons should never morph into light busy spinners on GET page loads.
const NO_BUSY_ON_GET_SELECTOR =
  '.nav-group button, .tabs button, [role="tab"], .ops-filter-pill, .kb-directory-leaf, .kb-directory-branch summary button, .kb-cat-combo-option, .kb-cat-combo-clear, .kb-cat-combo-toggle, button[data-no-busy="true"]';
const ALWAYS_NO_BUSY_SELECTOR = '.nav-group button, button[data-no-busy="true"]';

let installed = false;
let lastInteraction: TrackedInteraction | null = null;

interface BusyState {
  count: number;
  startedAt: number;
  safetyTimer?: number;
  clearTimer?: number;
}

const busyMap = new WeakMap<HTMLButtonElement, BusyState>();
const clickTimerMap = new WeakMap<HTMLButtonElement, number>();

function triggerClickPulse(button: HTMLButtonElement) {
  if (button.disabled || button.getAttribute("aria-disabled") === "true") return;
  const prevTimer = clickTimerMap.get(button);
  if (prevTimer) window.clearTimeout(prevTimer);
  button.classList.remove("btn-clicked");
  // Force reflow so rapid consecutive clicks replay the feedback animation cleanly.
  void button.offsetWidth;
  button.classList.add("btn-clicked");
  const timer = window.setTimeout(() => {
    button.classList.remove("btn-clicked");
    clickTimerMap.delete(button);
  }, 380);
  clickTimerMap.set(button, timer);
}

function recordButton(button: HTMLButtonElement | null) {
  if (!button || button.disabled || button.getAttribute("aria-disabled") === "true") return;
  lastInteraction = { button, at: Date.now() };
}

export function installGlobalButtonFeedback(): void {
  if (installed || typeof document === "undefined") return;
  installed = true;

  document.addEventListener(
    "click",
    (event) => {
      const target = event.target as HTMLElement | null;
      const button = target?.closest?.("button") as HTMLButtonElement | null;
      if (!button) return;
      triggerClickPulse(button);
      recordButton(button);
    },
    { capture: true, passive: true },
  );

  document.addEventListener(
    "submit",
    (event) => {
      const submitEvent = event as SubmitEvent;
      let button = submitEvent.submitter as HTMLButtonElement | null;
      if (!button || button.tagName !== "BUTTON") {
        const form = event.target as HTMLFormElement | null;
        button = form?.querySelector?.(
          'button[type="submit"], button:not([type])',
        ) as HTMLButtonElement | null;
      }
      if (button) {
        triggerClickPulse(button);
        recordButton(button);
      }
    },
    { capture: true, passive: true },
  );
}

function releaseButtonBusy(button: HTMLButtonElement) {
  const state = busyMap.get(button);
  if (!state) return;
  state.count = Math.max(0, state.count - 1);
  if (state.count > 0) return;

  if (state.safetyTimer) {
    window.clearTimeout(state.safetyTimer);
    state.safetyTimer = undefined;
  }
  const elapsed = Date.now() - state.startedAt;
  const remain = Math.max(0, MIN_BUSY_VISIBLE_MS - elapsed);
  const cleanup = () => {
    const latest = busyMap.get(button);
    if (latest && latest.count > 0) return;
    delete button.dataset.btnBusy;
    busyMap.delete(button);
  };
  if (remain > 0) {
    state.clearTimer = window.setTimeout(cleanup, remain);
  } else {
    cleanup();
  }
}

/**
 * Called by `api()` right before `fetch()`. If the request was initiated right after a
 * button click/submit, marks that button busy until the returned release callback runs.
 */
export function trackButtonApiRequest(path: string, method: string): (() => void) | null {
  if (typeof document === "undefined" || !lastInteraction) return null;
  const { button, at } = lastInteraction;
  const age = Date.now() - at;
  if (age > INTERACTION_WINDOW_MS || !button.isConnected) return null;

  const isMutation = method !== "GET" && method !== "HEAD";
  if (BACKGROUND_POLL_RE.test(path) || button.matches(ALWAYS_NO_BUSY_SELECTOR)) {
    return null;
  }
  if (!isMutation && button.matches(NO_BUSY_ON_GET_SELECTOR)) {
    return null;
  }

  let state = busyMap.get(button);
  if (state) {
    if (state.clearTimer) {
      window.clearTimeout(state.clearTimer);
      state.clearTimer = undefined;
    }
    state.count += 1;
  } else {
    state = { count: 1, startedAt: Date.now() };
    busyMap.set(button, state);
    button.dataset.btnBusy = "true";
  }

  if (state.safetyTimer) window.clearTimeout(state.safetyTimer);
  state.safetyTimer = window.setTimeout(() => {
    delete button.dataset.btnBusy;
    busyMap.delete(button);
  }, MAX_BUSY_SAFETY_MS);

  let released = false;
  return () => {
    if (released) return;
    released = true;
    releaseButtonBusy(button);
  };
}
