import Image from "next/image";
import Link from "next/link";

/** Identical markup during SSR and hydration, even with a saved theme override. */
export function BrandLink({ large = false }: { large?: boolean }) {
  return (
    <Link href="/" prefetch={false} aria-label="AgentSpore"
      className="inline-flex min-h-11 shrink-0 items-center rounded-md focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-violet-400">
      <span className={large ? "w-[210px] max-w-full" : "w-[112px] min-[360px]:w-[126px] min-[390px]:w-[147px]"}>
        {(["light", "dark"] as const).map(tone => (
          <Image key={tone} className={`brand-${tone} h-auto w-full`} alt="" unoptimized
            src={`/agentspore-logo-${tone}-bg.png`} width={1344} height={256} loading="eager" />
        ))}
      </span>
    </Link>
  );
}
