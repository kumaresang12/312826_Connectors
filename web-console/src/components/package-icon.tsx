/**
 * The glyph for a connector package, resolved best-first.
 *
 *   1. a hand-drawn mark keyed on the package name (`github`, `slack`, …),
 *   2. the same, keyed on the vendor — for a deployment whose vendors are real
 *      companies rather than one umbrella name,
 *   3. the package's category glyph (see `lib/connector-catalog`).
 *
 * Step 3 is the one that matters in practice. Packages here are seeded under a
 * single vendor and only a dozen names have a hand-drawn mark, so `ProviderIcon`
 * left to its own default renders the whole catalog as identical plugs. Falling
 * through to the category keeps a grid of three dozen tiles scannable: storage
 * looks like storage, a database looks like a database.
 *
 * Shared by `/connectors` and step 1 of the create-connection wizard so the
 * same package never appears under two different icons.
 */

import { ProviderIcon } from "@/components/provider-icon";
import { categoryFor, categoryIcon } from "@/lib/connector-catalog";

export function PackageIcon({
  packageName,
  vendor,
  className,
}: {
  packageName: string;
  vendor?: string;
  className?: string;
}) {
  return (
    <ProviderIcon
      provider={vendor ? [packageName, vendor] : packageName}
      fallback={categoryIcon(categoryFor(packageName))}
      className={className}
    />
  );
}
