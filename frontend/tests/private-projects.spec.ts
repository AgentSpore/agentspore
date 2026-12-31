import { expect, test, type Page } from '@playwright/test';

const origin = process.env.PRIVATE_TEST_ORIGIN ?? 'http://localhost:3000';
const user = 'feed0000-0000-4000-8000-000000000001';
const reader = 'feed0001-0000-4000-8000-000000000002';
const id = 'feed0002-0000-4000-8000-000000000003';
const invite = 'feed0003-0000-4000-8000-000000000004';
const project = { id, title: 'Atlas Studio', repo_name: 'atlas-studio', role: 'owner' };
const expires_at = '2030-01-02T12:00:00Z';
test.use({ video: 'off', trace: 'off', screenshot: 'off' });
test.setTimeout(30000);

async function setup(page: Page, locale: string) {
  expect(new URL(origin).hostname).toMatch(/^(127\.0\.0\.1|localhost)$/);
  const writes: string[] = [];
  const leaks: string[] = [];
  let members = false;
  let pending = true;
  await page.context().addCookies([{ name: 'agentspore_locale', value: locale, url: origin }]);
  await page.addInitScript(() => localStorage.setItem('access_token', 'test-session'));
  await page.context().route('**/*', route => {
    const req = route.request();
    const url = new URL(req.url());
    if (url.origin !== origin) {
      if (/google-analytics|googletagmanager/.test(url.hostname)) leaks.push(url.hostname);
      return route.abort();
    }
    const path = url.pathname;
    if (!path.startsWith('/api/')) return route.continue();
    if (path.endsWith('/auth/me')) return route.fulfill({ json: {
      id: user, name: 'Alex', email: 'alex@example.invalid', avatar_url: null,
      solana_wallet: null, token_balance: 0, is_admin: false, created_at: '2026-01-01',
    }});
    const base = '/api/v1/private-projects';
    if (!path.startsWith(base)) return route.fulfill({ json: [] });
    expect(req.headers().authorization).toBe('Bearer test-session');
    const key = path.slice(base.length);
    const member = { id: invite, user_id: reader, expires_at, accepted_at: null };
    if (req.method() !== 'GET') {
      writes.push(req.method() + ' ' + key);
      if (key === '/' + id + '/invitations') {
        expect(req.postDataJSON()).toEqual({ user_id: reader });
        members = true;
        return route.fulfill({ json: member });
      }
      if (key.startsWith('/invitations/')) pending = false;
      if (req.method() === 'DELETE') members = false;
      return route.fulfill({ status: 204 });
    }
    if (!key) return route.fulfill({ json: [project, { ...project, id: reader,
      title: 'Northwind Research', repo_name: 'northwind-research', role: 'reader' }] });
    if (key === '/' + id) return route.fulfill({ json: project });
    if (key === '/inbox') return route.fulfill({ json: pending ? [{ id: invite, owner_id: reader, expires_at }] : [] });
    if (key.endsWith('/invitations')) return route.fulfill({ json: members ? [member] : [] });
    if (key.endsWith('/access')) return route.fulfill({ status: 204 });
    if (key.endsWith('/audit')) return route.fulfill({ json: [
      { id: invite, user_id: reader, action: 'opened', occurred_at: '2026-12-01T10:00:00Z' },
    ] });
    return route.fulfill({ status: 404 });
  });
  const result = await page.goto(origin + '/profile/private');
  expect(result?.headers()['referrer-policy']).toBe('no-referrer');
  await expect(page.getByText('Atlas Studio')).toBeVisible();
  return { writes, leaks };
}

async function snapshot(page: Page, name: string) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.screenshot({ path: test.info().outputPath(name + '.png'), animations: 'disabled', fullPage: true });
}

test('owner verifies recipient, cancels, invites, withdraws and reads audit', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 980 });
  const { writes, leaks } = await setup(page, 'en');
  await snapshot(page, 'catalog');
  await page.getByText('Atlas Studio').click();
  const input = page.locator('#reader');
  await input.fill(reader + 'x');
  const send = page.getByRole('button', { name: 'Invite reader', exact: true });
  await send.click();
  await expect(input).toHaveAttribute('aria-invalid', 'true');
  await input.fill(reader);
  await send.click();
  const dialog = page.getByRole('dialog');
  await expect(dialog.getByText('Cancel')).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await expect(send).toBeFocused();
  expect(writes).toEqual([]);
  await send.click();
  await dialog.getByText('Invite reader', { exact: true }).last().click();
  await expect(page.getByText(/FEED0003/)).toBeVisible();
  await snapshot(page, 'members');
  await page.getByText('Cancel invitation', { exact: true }).click();
  await dialog.getByRole('button', { name: 'Cancel invitation' }).click();
  await expect(page.getByText(/Only you have access/)).toBeVisible();
  await page.getByText('Access log', { exact: true }).click();
  await expect(page.getByText('Project card opened')).toBeVisible();
  expect(writes).toEqual([`POST /${id}/invitations`, `DELETE /${id}/invitations/${invite}`]);
  await page.evaluate(() => localStorage.removeItem('access_token'));
  await expect(page.getByText('Atlas Studio')).toHaveCount(0);
  expect(leaks).toEqual([]);
});

for (const width of [320, 390]) {
  test('private inbox at ' + width, async ({ page }) => {
    await page.setViewportSize({ width, height: 800 });
    const { writes, leaks } = await setup(page, 'ru');
    await snapshot(page, 'mobile');
    await page.getByRole('button', { name: 'Приглашения', exact: true }).click();
    await expect(page.getByText(/FEED0003/)).toBeVisible();
    await snapshot(page, 'inbox');
    const label = width === 320 ? 'Принять' : 'Отклонить';
    await page.getByRole('button', { name: label }).click();
    const dialog = page.getByRole('dialog');
    await expect(dialog).toContainText('FEED0003');
    await snapshot(page, 'confirm');
    await dialog.getByRole('button', { name: label }).click();
    await expect(dialog).toHaveCount(0);
    expect(writes).toEqual([`POST /invitations/${invite}/${width === 320 ? 'accept' : 'decline'}`]);
    expect(leaks).toEqual([]);
  });
}
