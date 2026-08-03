import { createFileRoute } from "@tanstack/react-router";
import { ComingSoon } from "@/components/coming-soon";

export const Route = createFileRoute("/integrations_/new")({
  head: () => ({
    meta: [
      { title: "New integration \u00b7 plumbr" },
      { name: "description", content: "OpenAPI \u2192 MCP tool generation is queued for a later phase." },
    ],
  }),
  component: () => (
    <ComingSoon
      title="New integration"
      note="OpenAPI \u2192 MCP tool generation is queued for a later phase."
    />
  ),
});
