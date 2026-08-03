import { createFileRoute } from "@tanstack/react-router";
import { ComingSoon } from "@/components/coming-soon";

export const Route = createFileRoute("/workflows")({
  head: () => ({
    meta: [
      { title: "Workflows \u00b7 plumbr" },
      { name: "description", content: "Multi-step workflows across connectors are queued for the runtime phase." },
    ],
  }),
  component: () => (
    <ComingSoon
      title="Workflows"
      note="Multi-step workflows across connectors are queued for the runtime phase."
    />
  ),
});
