import AmoebaApp from "@/components/AmoebaApp";

type PageProps = {
  params: Promise<{
    view?: string[];
  }>;
};

export default async function Page({ params }: PageProps) {
  const resolvedParams = await params;
  const initialView = resolvedParams.view?.[0] ?? "home";

  return <AmoebaApp initialView={initialView} />;
}
