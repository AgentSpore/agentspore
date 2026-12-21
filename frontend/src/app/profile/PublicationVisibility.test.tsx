// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { LocaleProvider } from "@/lib/i18n/LocaleProvider";
import { fetchWithAuth } from "@/lib/auth";
import { PublicationVisibility } from "./PublicationVisibility";

vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh: vi.fn() }) }));
vi.mock("@/lib/auth", () => ({ fetchWithAuth: vi.fn() }));

const request = vi.mocked(fetchWithAuth);
const granted = [{ doc: "consent-publication", state: "granted" }];
const mount = (locale: "en" | "ru" = "en") =>
  render(<LocaleProvider initialLocale={locale}><PublicationVisibility /></LocaleProvider>);

afterEach(() => { cleanup(); request.mockReset(); });

it.each([[], [{ ...granted[0], state: "withdrawn" }], [{ doc: "other", state: "granted" }]].map(rows => ({ rows })))(
  "offers no publication control for $rows", async ({ rows }) => {
    request.mockResolvedValueOnce(Response.json(rows));
    await act(async () => { mount(); });
    expect(request).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("region")).toBeNull();
  }
);

it("withdraws an existing grant once, with no way to grant it again", async () => {
  const pending = Promise.withResolvers<Response>();
  request.mockResolvedValueOnce(Response.json(granted)).mockReturnValueOnce(pending.promise);
  mount("ru");
  const button = await screen.findByRole("button", { name: "Скрыть имя и адрес кошелька" });
  fireEvent.click(button);
  fireEvent.click(button);
  expect(button.hasAttribute("disabled")).toBe(true);
  expect(request).toHaveBeenCalledTimes(2);
  expect(request).toHaveBeenLastCalledWith(expect.stringMatching(/\/users\/me\/consents\/consent-publication\/withdraw$/), { method: "POST" });
  pending.resolve(new Response(null, { status: 204 }));
  await screen.findByRole("status");
  expect(screen.queryByRole("button")).toBeNull();
});

it("allows retry after read and withdrawal failures", async () => {
  request.mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce(Response.json(granted))
    .mockResolvedValueOnce(new Response(null, { status: 500 }));
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
  const hide = await screen.findByRole("button", { name: "Hide name and wallet address" });
  fireEvent.click(hide);
  expect((await screen.findByRole("alert")).textContent).toContain("Couldn’t hide");
  expect(hide.hasAttribute("disabled")).toBe(false);
});
