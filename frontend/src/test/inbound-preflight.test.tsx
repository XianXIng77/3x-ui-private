import { fireEvent, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import PreflightButton from '@/pages/inbounds/preflight/PreflightButton';
import { parameters, progress, type Task, steps } from '@/pages/inbounds/preflight/preflight';
import { readToken, rememberToken } from '@/pages/inbounds/preflight/tokenStore';
import { HttpUtil, Msg } from '@/utils';
import { renderWithProviders } from './test-utils';

vi.mock('@/pages/inbounds/preflight/tokenStore', () => ({
  readToken: vi.fn(),
  rememberToken: vi.fn(),
}));

const serverStatus = (ipv4: string) => new Msg(true, '', { publicIP: { ipv4, ipv6: 'N/A' } });

const example = {
  domain: 'sg-01.example.com',
  port: 8443,
  ip: '8.8.8.8',
  token: 'demo-cloudflare-token-0001',
  email: 'ops@example.com',
};

const path = '/panel/api/inbounds/preflight';
const plan = { digest: 'b'.repeat(64), oldIp: '', overwrite: false, proxied: false };
const running: Task = {
  id: 'first',
  domain: example.domain,
  ip: example.ip,
  port: 8443,
  started: Date.now(),
  state: 'running',
  step: 'dns',
  done: { environment: Date.now() },
  skipped: false,
};
let records: Task[] = [];

function fillRequiredFields() {
  fireEvent.change(screen.getByLabelText(/Node subdomain/), { target: { value: example.domain } });
  fireEvent.change(screen.getByLabelText('Cloudflare API Token'), {
    target: { value: example.token },
  });
}

beforeEach(() => {
  sessionStorage.clear();
  records = [];
  vi.mocked(HttpUtil.post)
    .mockReset()
    .mockImplementation(async (url) => {
      if (url === path + '/preview') return new Msg(true, '', plan);
      if (url !== path + '/start') throw new Error('unexpected request');
      records = [running];
      return new Msg(true, '', records);
    });
  vi.mocked(HttpUtil.get)
    .mockReset()
    .mockImplementation(async (url) =>
      url === path ? new Msg(true, '', records) : serverStatus('8.8.8.8'),
    );
  vi.mocked(readToken).mockReset().mockResolvedValue(undefined);
  vi.mocked(rememberToken).mockReset().mockResolvedValue(undefined);
});

describe('inbound preflight', () => {
  it('uses the panel IPv4 and port 8443, and links to Cloudflare without losing the form', async () => {
    renderWithProviders(<PreflightButton isMobile={false} />);
    fireEvent.click(screen.getByRole('button', { name: 'Preflight' }));
    expect(await screen.findByDisplayValue('8.8.8.8')).toBeTruthy();
    expect(HttpUtil.get).toHaveBeenCalledWith('/panel/api/server/status', undefined, {
      silent: true,
    });
    expect(screen.getByDisplayValue('8443')).toBeTruthy();
    const domain = screen.getByLabelText<HTMLInputElement>(/Node subdomain/);
    expect(domain.value).toBe('');
    expect(domain.placeholder).toBe(example.domain);
    const email = screen.getByLabelText<HTMLInputElement>(/Contact email/);
    expect(email.value).toBe('');
    expect(email.placeholder).toBe(example.email);
    const token = screen.getByLabelText<HTMLInputElement>('Cloudflare API Token');
    expect(token.value).toBe('');
    expect(token.placeholder).toMatch(/^cfut_[A-Za-z0-9_-]{40,}$/);
    const hint = screen.getByText(/Zone → Zone → Read.*Zone → DNS → Edit/);
    expect(token.getAttribute('aria-describedby')?.split(' ')).toContain(hint.id);
    const link = screen.getByRole('link', { name: 'Get API token' });
    expect(link.getAttribute('href')).toBe('https://dash.cloudflare.com/profile/api-tokens');
    expect(link.getAttribute('target')).toBe('_blank');
    expect(rememberToken).not.toHaveBeenCalled();
  });

  it('does not overwrite a manually entered IP when the server responds later', async () => {
    let respond!: (value: Msg) => void;
    const pending = new Promise<Msg>((resolve) => {
      respond = resolve;
    });
    vi.mocked(HttpUtil.get).mockImplementation(async (url) =>
      url === path ? new Msg(true, '', []) : pending,
    );
    renderWithProviders(<PreflightButton isMobile />);
    fireEvent.click(screen.getByRole('button', { name: 'Preflight' }));
    const ip = await screen.findByLabelText(/Public IPv4 address/);
    fireEvent.change(ip, { target: { value: '192.0.2.16' } });
    respond(serverStatus('8.8.8.8'));
    await waitFor(() => expect(ip.getAttribute('placeholder')).toBe('8.8.8.8'));
    expect(screen.getByDisplayValue('192.0.2.16')).toBe(ip);
  });

  it('requests manual input rather than substituting the fixture when IPv4 is unavailable', async () => {
    vi.mocked(HttpUtil.get).mockImplementation(async (url) =>
      url === path ? new Msg(true, '', []) : serverStatus('N/A'),
    );
    renderWithProviders(<PreflightButton isMobile />);
    fireEvent.click(screen.getByRole('button', { name: 'Preflight' }));
    const input = await screen.findByPlaceholderText<HTMLInputElement>(/No public IPv4/);
    expect(input.value).toBe('');
  });

  it('restores, replaces and clears the browser token independently of task execution', async () => {
    const saved = 'preflight-test-token-12345';
    vi.mocked(readToken).mockResolvedValueOnce(saved);
    renderWithProviders(<PreflightButton isMobile={false} />);
    fireEvent.click(screen.getByRole('button', { name: 'Preflight' }));
    const token = await screen.findByDisplayValue(saved);
    expect(rememberToken).not.toHaveBeenCalled();
    fireEvent.change(token, { target: { value: 'short' } });
    expect(rememberToken).not.toHaveBeenCalled();
    const updated = 'preflight-test-token-67890';
    fireEvent.change(token, { target: { value: updated } });
    expect(rememberToken).toHaveBeenCalledWith(updated);
    fireEvent.change(token, { target: { value: '' } });
    expect(rememberToken).toHaveBeenLastCalledWith('');
    expect(HttpUtil.post).not.toHaveBeenCalled();
  });

  it('validates the node parameters while accepting a blank contact email', () => {
    expect(parameters.parse({ ...example, domain: 'SG-01.Example.com.', email: '' }).domain).toBe(
      example.domain,
    );
    for (const invalid of [
      { domain: 'example.com' },
      { domain: 'https://node.example.com' },
      { domain: 'bad..example.com' },
      { port: 65536 },
      { port: 0 },
      { port: 1.2 },
      { ip: '203.0.113.18' },
      { ip: '127.0.0.1' },
      { ip: '10.0.0.1' },
      { ip: '999.1.1.1' },
      { token: 'short' },
      { email: 'bad' },
    ]) {
      expect(parameters.safeParse({ ...example, ...invalid }).success).toBe(false);
    }
  });

  it('checks Cloudflare before confirmation and resumes a server task on remount', async () => {
    const view = renderWithProviders(<PreflightButton isMobile={false} />);
    fireEvent.click(screen.getByRole('button', { name: 'Preflight' }));
    await screen.findByDisplayValue(example.ip);
    fillRequiredFields();
    fireEvent.click(screen.getByRole('button', { name: 'Run' }));
    const title = await screen.findByText('Run this preflight task?');
    expect(title.closest('[role="dialog"]')?.textContent).not.toContain(example.token);
    expect(HttpUtil.post).toHaveBeenCalledTimes(1);
    expect(HttpUtil.post).toHaveBeenCalledWith(
      path + '/preview',
      { ...example, email: '' },
      expect.objectContaining({ silent: true }),
    );
    fireEvent.click(screen.getByText('Back to edit'));
    expect(records).toHaveLength(0);
    fireEvent.click(screen.getByRole('button', { name: 'Run' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Confirm run' }));
    expect(await screen.findByRole('button', { name: 'Preflight 13%' })).toBeTruthy();
    expect(HttpUtil.post).toHaveBeenLastCalledWith(
      path + '/start',
      { ...example, email: '', confirmed: true, confirmation: '', digest: plan.digest },
      expect.anything(),
    );
    expect(sessionStorage.length).toBe(0);
    view.unmount();
    renderWithProviders(<PreflightButton isMobile={false} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Preflight 13%' }));
    expect(await screen.findByText(/continues on the server/)).toBeTruthy();
    records = [
      {
        ...running,
        state: 'success',
        step: 'dryRun',
        done: Object.fromEntries(steps.map((step) => [step, Date.now()])),
      },
    ];
    expect(await screen.findByText(/renewal test passed/, {}, { timeout: 4000 })).toBeTruthy();
    expect(progress(records[0]).percent).toBe(100);
  }, 10000);

  it('shows server errors and a skipped handshake at the actual steps', async () => {
    records = [
      { ...running, state: 'failed', error: 'Provider rejected this record' },
      {
        ...running,
        id: 'next',
        domain: 'hk-02.example.com',
        state: 'pending',
        step: 'verify',
        skipped: true,
        done: Object.fromEntries(
          steps.filter((step) => step !== 'verify').map((step) => [step, Date.now()]),
        ),
      },
    ];
    renderWithProviders(<PreflightButton isMobile />);
    fireEvent.click(screen.getByRole('button', { name: 'Preflight' }));
    const history = await screen.findByRole('tab', { name: /Task history/ });
    fireEvent.click(history);
    fireEvent.click(await screen.findByText(example.domain));
    expect(await screen.findByText('Provider rejected this record')).toBeTruthy();
    fireEvent.click(history);
    fireEvent.click(await screen.findByText('hk-02.example.com'));
    expect(await screen.findByText(/port is not published/)).toBeTruthy();
    expect(screen.getAllByRole('listitem').filter((row) => row.querySelector('time'))).toHaveLength(
      7,
    );
  });

  it('requires a typed confirmation for an overwrite even if only proxying changes', async () => {
    vi.mocked(HttpUtil.post).mockResolvedValueOnce(
      new Msg(true, '', { ...plan, overwrite: true, oldIp: example.ip, proxied: true }),
    );
    renderWithProviders(<PreflightButton isMobile={false} />);
    fireEvent.click(screen.getByRole('button', { name: 'Preflight' }));
    await screen.findByDisplayValue(example.ip);
    fillRequiredFields();
    fireEvent.click(screen.getByRole('button', { name: 'Run' }));
    const confirm = await screen.findByRole('button', { name: 'Confirm run' });
    expect(confirm.hasAttribute('disabled')).toBe(true);
    fireEvent.change(screen.getByLabelText(/Retype the subdomain/), {
      target: { value: example.domain },
    });
    fireEvent.click(confirm);
    await waitFor(() =>
      expect(HttpUtil.post).toHaveBeenLastCalledWith(
        path + '/start',
        expect.objectContaining({ confirmation: example.domain }),
        expect.anything(),
      ),
    );
  });

  it('does not start a task when preview fails', async () => {
    vi.mocked(HttpUtil.post).mockResolvedValueOnce(new Msg(false, 'Access denied'));
    renderWithProviders(<PreflightButton isMobile={false} />);
    fireEvent.click(screen.getByRole('button', { name: 'Preflight' }));
    await screen.findByDisplayValue(example.ip);
    fillRequiredFields();
    fireEvent.click(screen.getByRole('button', { name: 'Run' }));
    expect(await screen.findByText('Access denied')).toBeTruthy();
    expect(HttpUtil.post).toHaveBeenCalledTimes(1);
    expect(records).toHaveLength(0);
  });
});
