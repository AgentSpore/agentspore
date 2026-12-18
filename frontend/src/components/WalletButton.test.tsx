// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { hexToString, type Hex } from "viem";
import { WagmiProvider } from "wagmi";
import { LocaleProvider } from "@/lib/i18n/LocaleProvider";
import { wagmiConfig } from "@/lib/wagmi";
import { WalletButton } from "./WalletButton";

vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh: vi.fn() }) }));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  localStorage.clear();
});

it("signs the link message with the connected injected account and disconnects", async () => {
  const account = "0x1111111111111111111111111111111111111111";
  let rejectSignature = true;
  const request = vi.fn(async ({ method }: { method: string; params?: unknown[] }) => {
    if (method === "eth_requestAccounts" || method === "eth_accounts") return [account];
    if (method === "eth_chainId") return "0x2105";
    if (method === "personal_sign" && rejectSignature) throw new Error("Signature declined");
    if (method === "personal_sign") return "0x1234";
    if (method === "wallet_revokePermissions") return null;
    throw new Error("Unexpected wallet call " + method);
  });
  vi.stubGlobal("ethereum", { request, on: vi.fn(), removeListener: vi.fn() });
  vi.stubGlobal("alert", vi.fn());
  const send = vi.fn<(url: string, init: RequestInit) => Promise<Response>>()
    .mockResolvedValue(new Response(null, { status: 204 }));
  vi.stubGlobal("fetch", send);
  render(
    <LocaleProvider initialLocale="en">
      <WagmiProvider config={wagmiConfig} reconnectOnMount={false}>
        <QueryClientProvider client={new QueryClient()}>
          <WalletButton authToken="synthetic" />
        </QueryClientProvider>
      </WagmiProvider>
    </LocaleProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: /Connect Wallet/ }));
  fireEvent.click(await screen.findByRole("button", { name: "Link" }));
  await waitFor(() => expect(window.alert).toHaveBeenCalledWith(expect.stringContaining("Signature declined")));
  expect(send).not.toHaveBeenCalled();
  rejectSignature = false;
  fireEvent.click(screen.getByRole("button", { name: "Link" }));
  await waitFor(() => expect(send).toHaveBeenCalledTimes(1));
  const [url, options] = send.mock.calls[0];
  expect(url).toMatch(/\/api\/v1\/users\/wallet$/);
  expect(options.method).toBe("PATCH");
  const body = JSON.parse(String(options.body));
  const signed = request.mock.calls.findLast(([call]) => call.method === "personal_sign")?.[0].params;
  expect(signed?.[1]).toBe(account);
  expect(hexToString(signed?.[0] as Hex)).toBe(body.message);
  expect(body).toMatchObject({ wallet_address: account, signature: "0x1234" });
  fireEvent.click(screen.getByRole("button", { name: "Disconnect wallet" }));
  await screen.findByRole("button", { name: /Connect Wallet/ });
});
