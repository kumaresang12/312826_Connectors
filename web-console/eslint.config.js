import js from "@eslint/js";
import eslintPluginPrettier from "eslint-plugin-prettier/recommended";
import globals from "globals";
import reactHooks from "eslint-plugin-react-hooks";
import reactRefresh from "eslint-plugin-react-refresh";
import tseslint from "typescript-eslint";

export default tseslint.config(
  { ignores: ["dist", ".output", ".vinxi"] },
  {
    extends: [js.configs.recommended, ...tseslint.configs.recommended],
    files: ["**/*.{ts,tsx}"],
    languageOptions: {
      ecmaVersion: 2020,
      globals: globals.browser,
    },
    plugins: {
      "react-hooks": reactHooks,
      "react-refresh": reactRefresh,
    },
    rules: {
      ...reactHooks.configs.recommended.rules,
      "no-restricted-imports": [
        "error",
        {
          paths: [
            {
              name: "server-only",
              message:
                "TanStack Start does not use the Next.js `server-only` package. Rename the module to `*.server.ts` or mark it with `@tanstack/react-start/server-only`.",
            },
          ],
          patterns: [
            {
              // Phase 5.6.3: the mock-data scaffold used during the console
              // MVP has been deleted. Every page must now speak to the live
              // gateway via `@/lib/api/hooks`; a `ProblemDetail`-shaped
              // banner is the correct fallback when a call fails, not a
              // mock fixture. The pattern is narrow (`lib/mock-data*`) so
              // shared test fixtures under, e.g., `__mocks__/` are still
              // fair game.
              group: [
                "@/lib/mock-data",
                "@/lib/mock-data.*",
                "@/lib/mock/*",
                "**/lib/mock-data",
                "**/lib/mock-data.*",
                "**/lib/mock/*",
              ],
              message:
                "The mock-data scaffold was removed in Phase 5.6.3. Use `@/lib/api/hooks` and render a ProblemDetail-shaped empty/error state instead.",
            },
          ],
        },
      ],
      "react-refresh/only-export-components": ["warn", { allowConstantExport: true }],
      "@typescript-eslint/no-unused-vars": "off",
    },
  },
  eslintPluginPrettier,
);
