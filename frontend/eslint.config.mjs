// eslint flat config (eslint + tsc in CI).
// Minimal: typescript-eslint "recommended" (base, NOT type-aware — no
// parser-project config), plus the repo's own ignores.
import eslint from "@eslint/js";
import tseslint from "typescript-eslint";

export default tseslint.config(
  {
    ignores: ["dist/**", "node_modules/**", "src/__tests__/__snapshots__/**"],
  },
  eslint.configs.recommended,
  ...tseslint.configs.recommended,
);