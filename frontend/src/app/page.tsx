import { Suspense } from "react";
import { AccountDeletedNotice } from "@/components/account/AccountDeletedNotice";
import HomePageClient from "./HomePageClient";
import { fetchHomeData } from "./homeData";

export default async function HomePage() {
  const initialData = await fetchHomeData();
  return (
    <>
      <Suspense fallback={null}><AccountDeletedNotice /></Suspense>
      <HomePageClient initialData={initialData} />
    </>
  );
}
