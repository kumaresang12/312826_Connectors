import { PageHeader } from "@/components/page-header";
import { Card, CardContent } from "@/components/ui/card";
import { Sparkles } from "lucide-react";

export function ComingSoon(props: {
  title: string;
  note?: string;
  backTo?: string;
  backLabel?: string;
}) {
  const {
    title,
    note = "This page is part of the wider plumbr surface and will land in a later phase.",
    backTo = "/",
    backLabel = "Back to dashboard",
  } = props;

  return (
    <div className="mx-auto max-w-3xl space-y-6 p-6 lg:p-8">
      <a
        href={backTo}
        className="inline-flex items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground"
      >
        {backLabel}
      </a>

      <PageHeader
        eyebrow="Coming soon"
        title={title}
        description="Not part of the MVP surface yet."
      />

      <Card className="border-dashed border-border/60">
        <CardContent className="flex flex-col items-center gap-4 p-10 text-center">
          <div className="bg-brand-gradient flex h-12 w-12 items-center justify-center rounded-xl shadow-[var(--shadow-glow)]">
            <Sparkles className="h-6 w-6 text-brand-foreground" />
          </div>
          <div className="max-w-md space-y-2">
            <p className="font-display text-xl">On the roadmap.</p>
            <p className="text-sm text-muted-foreground">{note}</p>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
