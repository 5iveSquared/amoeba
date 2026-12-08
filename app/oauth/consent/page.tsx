import { ConsentScreen } from "@/components/oauth/OAuthConsent";

type PageProps = {
  searchParams: Promise<{
    authorization_id?: string | string[];
  }>;
};

export default async function Page({ searchParams }: PageProps) {
  const { authorization_id: authorizationId } = await searchParams;
  return (
    <ConsentScreen authorizationId={typeof authorizationId === "string" ? authorizationId : null} />
  );
}
