/**
 * Device hero images: the user-supplied isometric renders, keyed by
 * model-match. The PNGs ship INLINE (`?inline` → data URI) so the HACS
 * bundle stays a single file; the optimized sources are ≤256px on the long
 * edge, 64-color palleted, ~6–10 KB each — ~42 KB base64 across the four.
 *
 * Matching is contains-based on the slugified device name/model/config
 * title (never a hardcoded device list — whatever the registry serves is
 * matched by substring); `null` ⇒ the caller keeps the silhouette fallback.
 *
 * Provenance: the Orin Nano / AGX Orin / AGX Thor renders come from
 * github.com/NVIDIA-AI-IOT/jetson-ai-lab (see NOTICE); the DGX Spark render
 * is original. The same four bytes ship inside the integration
 * (`custom_components/jolt/assets/device-images/`, mirrored by convention).
 */

import agxOrin from "./assets/devices/optimized/agx_orin.png?inline";
import agxThor from "./assets/devices/optimized/agx_thor.png?inline";
import dgxSpark from "./assets/devices/optimized/dgx_spark.png?inline";
import orinNano from "./assets/devices/optimized/orin_nano.png?inline";

export const DEVICE_IMAGES = {
  agxThor,
  agxOrin,
  orinNano,
  dgxSpark,
} as const;

export type DeviceImageKey = keyof typeof DEVICE_IMAGES;

/** Lowercase, non-alphanumerics → underscores (the slug space). */
export function slugify(text: string | null | undefined): string {
  return (text ?? "")
    .toLowerCase()
    .normalize("NFKD")
    .replace(/[^a-z0-9]+/g, "_");
}

/**
 * Ordered contains-match: more-specific families first, so "AGX Thor"
 * resolves to the Thor render before the generic AGX rule sees it. Orin NX
 * has no asset ⇒ null (silhouette), as does any unknown model.
 */
const MATCHERS: ReadonlyArray<readonly [DeviceImageKey, RegExp]> = [
  ["agxThor", /thor/],
  ["dgxSpark", /dgx|spark/],
  ["agxOrin", /agx_orin|agx.*orin/],
  ["orinNano", /orin_nano|nano/],
];

/** The matched image data URI, or null when no rule fires. */
export function deviceImage(
  ...sources: (string | null | undefined)[]
): string | null {
  const slug = slugify(sources.filter(Boolean).join(" "));
  if (slug === "") return null;
  for (const [key, pattern] of MATCHERS) {
    if (pattern.test(slug)) return DEVICE_IMAGES[key];
  }
  return null;
}
