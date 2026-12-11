"use client";

import { useTranslations } from '@/lib/i18n/LocaleProvider';
import { accountMessages } from '@/lib/i18n/account';
import { API_URL } from "@/lib/api";
import { useOAuthProviders } from "@/hooks/useOAuthProviders";
import { rememberClaimReturn } from "@/lib/agent-claim";
import { useLocale } from '@/lib/i18n/LocaleProvider';
import { AUTH_FLOW_MESSAGES } from '@/lib/i18n/authFlow';
import { readSignupSource, withSignupSource } from "@/lib/funnel/signup-source";
import { ConsentChecks, type Consent } from "./ConsentChecks";

const BUTTON = "flex scroll-mb-40 items-center justify-center gap-3 w-full py-3 rounded-lg border border-neutral-800/50 bg-neutral-900/50 text-sm text-neutral-300 " +
  "transition-[background-color,border-color] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-violet-300";

type OAuthButtonsProps = { nextUrl: string; consent: Consent; onConsentChange: (next: Consent) => void; showChecks: boolean };

/** Third-party sign-in buttons, always enabled; ticked sign-up boxes add the consent flag to the start URL. Renders nothing until a provider is enabled. */
export function OAuthButtons({ nextUrl, consent, onConsentChange, showChecks }: OAuthButtonsProps) {
  const tr = useTranslations(accountMessages);
  const flowTr = useTranslations(AUTH_FLOW_MESSAGES);
  const { locale } = useLocale();
  const oauth = useOAuthProviders();
  if (!oauth.github && !oauth.google) return null;
  const ready = consent.terms && consent.processing;
  const base = ready ? `?consent=1&lang=${locale}${consent.publication ? "&publication=1" : ""}` : "";
  const query = withSignupSource(base, readSignupSource());
  const entry = (provider: "github" | "google", icon: React.ReactNode, label: string) => (
    <a onClick={() => rememberClaimReturn(nextUrl)} href={`${API_URL}/api/v1/oauth/${provider}${query}`}
      className={`${BUTTON} hover:bg-neutral-800/50 hover:border-neutral-700/50`}>{icon} {label}</a>
  );
  return (
          <>
              <div className="flex items-center gap-3 my-6">
                <div className="flex-1 h-px bg-neutral-800/50" />
                <span className="text-xs text-neutral-400">{tr('orSignInWith')}</span>
                <div className="flex-1 h-px bg-neutral-800/50" />
              </div>
              {showChecks && (
                <div className="mb-4 space-y-2">
                  <ConsentChecks value={consent} onChange={onConsentChange} />
                  <p className="text-xs text-neutral-400">{flowTr('consentOauthHint')}</p>
                </div>
              )}
              <div className="space-y-2.5">
                {oauth.github && entry("github", <GithubIcon />, tr('continueWithGitHub'))}
                {oauth.google && entry("google", <GoogleIcon />, tr('continueWithGoogle'))}
              </div>
            </>
  );
}

function GithubIcon() {
  return (
    <svg aria-hidden="true" className="shrink-0" width="16" height="16" viewBox="0 0 24 24" fill="currentColor">
      <path d="M12 0C5.37 0 0 5.37 0 12c0 5.3 3.438 9.8 8.205 11.385.6.113.82-.258.82-.577 0-.285-.01-1.04-.015-2.04-3.338.724-4.042-1.61-4.042-1.61C4.422 18.07 3.633 17.7 3.633 17.7c-1.087-.744.084-.729.084-.729 1.205.084 1.838 1.236 1.838 1.236 1.07 1.835 2.809 1.305 3.495.998.108-.776.417-1.305.76-1.605-2.665-.3-5.466-1.332-5.466-5.93 0-1.31.465-2.38 1.235-3.22-.135-.303-.54-1.523.105-3.176 0 0 1.005-.322 3.3 1.23.96-.267 1.98-.399 3-.405 1.02.006 2.04.138 3 .405 2.28-1.552 3.285-1.23 3.285-1.23.645 1.653.24 2.873.12 3.176.765.84 1.23 1.91 1.23 3.22 0 4.61-2.805 5.625-5.475 5.92.42.36.81 1.096.81 2.22 0 1.606-.015 2.896-.015 3.286 0 .315.21.69.825.57C20.565 21.795 24 17.295 24 12c0-6.63-5.37-12-12-12"/>
    </svg>
  );
}

function GoogleIcon() {
  return (
    <svg aria-hidden="true" className="shrink-0" width="16" height="16" viewBox="0 0 24 24">
      <path fill="#4285F4" d="M22.56 12.25c0-.78-.07-1.53-.2-2.25H12v4.26h5.92c-.26 1.37-1.04 2.53-2.21 3.31v2.77h3.57c2.08-1.92 3.28-4.74 3.28-8.09z"/>
      <path fill="#34A853" d="M12 23c2.97 0 5.46-.98 7.28-2.66l-3.57-2.77c-.98.66-2.23 1.06-3.71 1.06-2.86 0-5.29-1.93-6.16-4.53H2.18v2.84C3.99 20.53 7.7 23 12 23z"/>
      <path fill="#FBBC05" d="M5.84 14.09c-.22-.66-.35-1.36-.35-2.09s.13-1.43.35-2.09V7.07H2.18C1.43 8.55 1 10.22 1 12s.43 3.45 1.18 4.93l2.85-2.22.81-.62z"/>
      <path fill="#EA4335" d="M12 5.38c1.62 0 3.06.56 4.21 1.64l3.15-3.15C17.45 2.09 14.97 1 12 1 7.7 1 3.99 3.47 2.18 7.07l3.66 2.84c.87-2.6 3.3-4.53 6.16-4.53z"/>
    </svg>
  );
}
