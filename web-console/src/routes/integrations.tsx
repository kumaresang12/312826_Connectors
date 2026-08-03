import { createFileRoute } from "@tanstack/react-router";
import { ComingSoon } from "@/components/coming-soon";

export const Route = createFileRoute("/integrations")({
  head: () => ({
    meta: [
      { title: "Integrations \u00b7 plumbr" },
      { name: "description", content: "Import third-party OpenAPI specs as governed tool catalogues." },
    ],
  }),
  component: () => (
    <ComingSoon
      title="Integrations"
      note="Import third-party OpenAPI specs as governed tool catalogues."
    />
  ),
});
