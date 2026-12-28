/**
 * Shared DOM-probe helpers for the e2e suite.
 *
 * ══ Shadow-DOM walker ════════════════════════════════════════════════
 *
 * The deep probes run inside `page.evaluate` callbacks, whose source is
 * serialized to the browser — Node closures (imports, module constants)
 * do not cross the boundary. The one true walker therefore ships as a
 * self-contained installer that pins itself on `window`; `useDeepWalk`
 * installs it for every future document (init script) and the live one
 * (direct evaluate). Evaluate callbacks retrieve it from `window` — the
 * per-site `walk` copies this replaces had drifted between depth-capped
 * and uncapped variants; both collapse into the `maxDepth` parameter
 * (default uncapped) with the original depth-first, every-shadow-root
 * traversal unchanged.
 */

/** In-page walker signature (what `window.__joltDeepWalk` holds). */
export type DeepWalk = (
  root: ParentNode,
  visit: (el: Element, depth: number) => void,
  maxDepth?: number,
) => void;

/** Cast helper for the in-page probe surface (`window.__joltDeepWalk` +
 * `window.__joltQuery`). */
export interface DeepWalkWindow {
  __joltDeepWalk?: DeepWalk;
  /** Shadow-aware `querySelector` — the probe holder lives inside
   * home-assistant's shadow root, so plain document queries miss. */
  __joltQuery?: (selector: string) => Element | null;
}

/**
 * Self-contained installer. Serialized wholesale into the page by
 * `useDeepWalk` — keep it free of module-scope references.
 */
export function installDeepWalk(): void {
  const w = window as unknown as {
    __joltDeepWalk?: DeepWalk;
    __joltQuery?: (selector: string) => Element | null;
  };
  if (w.__joltDeepWalk && w.__joltQuery) return;
  w.__joltDeepWalk = (root, visit, maxDepth = Number.POSITIVE_INFINITY) => {
    const walk = (node: ParentNode, depth: number): void => {
      for (const el of Array.from(node.querySelectorAll("*"))) {
        visit(el, depth);
        const shadow = (el as HTMLElement).shadowRoot;
        if (shadow && depth < maxDepth) walk(shadow, depth + 1);
      }
    };
    walk(root, 0);
  };
  // Probe-card lookup that survives the shadow-nested mount (the probe
  // holder lives inside home-assistant's shadow root for Lit context).
  w.__joltQuery = (selector) => {
    const ha = document.querySelector("home-assistant");
    const rooted = ha?.shadowRoot ?? document;
    return rooted.querySelector(selector) ?? document.querySelector(selector);
  };
}

/**
 * Idempotently pin the walker for `page`: an init script covers every
 * document loaded afterwards, the direct evaluate covers the current one.
 * Safe to call repeatedly (the installer no-ops when already present).
 */
export async function useDeepWalk(page: import("@playwright/test").Page): Promise<void> {
  await page.addInitScript(installDeepWalk);
  await page.evaluate(installDeepWalk).catch(() => undefined);
}

/** Retrieve the walker at the top of an evaluate callback. */
export function deepWalkFrom(win: Window): DeepWalk {
  const deepWalk = (win as unknown as { __joltDeepWalk?: DeepWalk }).__joltDeepWalk;
  if (!deepWalk) throw new Error("shadow walker not installed (useDeepWalk)");
  return deepWalk;
}

/** Usage inside evaluate callbacks (type-only import — erased at runtime):
 *
 * ```ts
 * import type { DeepWalkWindow } from "../helpers/shadow";
 * const deepWalk = (window as unknown as DeepWalkWindow).__joltDeepWalk;
 * if (!deepWalk) throw new Error("shadow walker not installed");
 * ```
 */

// ══ Card identity constants ══════════════════════════════════════════
//
// Single rename point for the custom-element tags and probe hooks. The
// in-page halves of evaluate callbacks keep literal copies only where the
// serialized source cannot see imports; the shared probes (mountCard,
// editorProbe) receive them via evaluate args.

/** The device card custom element. */
export const DEVICE_CARD_TAG = "jolt-device-card";
/** The cluster card custom element. */
export const CLUSTER_CARD_TAG = "jolt-cluster-card";
/** The device card editor custom element. */
export const DEVICE_EDITOR_TAG = "jolt-device-card-editor";
/** Config `type` for the device card (HA prepends `custom:` itself). */
export const DEVICE_CARD_TYPE = `custom:${DEVICE_CARD_TAG}`;
/** Config `type` for the cluster card. */
export const CLUSTER_CARD_TYPE = `custom:${CLUSTER_CARD_TAG}`;
/** id of the fixed-position probe holder the specs mount cards into. */
export const PROBE_HOLDER_ID = "card-probe";
/** The mounted probe card (Playwright pierces the open shadow root). */
export const PROBE_CARD = `#${PROBE_HOLDER_ID} ${DEVICE_CARD_TAG}`;
