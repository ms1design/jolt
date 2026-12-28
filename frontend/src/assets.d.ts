/**
 * Ambient asset-module declarations: the device images import through
 * vite's `?inline` suffix (data-URI string at build AND test time — the
 * same pipeline serves vitest). No `vite/client` include: the card ships
 * only four PNGs and the bare declaration keeps tsconfig lean.
 */

declare module "*.png?inline" {
  const src: string;
  export default src;
}
