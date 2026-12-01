/** Tests for the Tiger Studio account card and printer import. */

import { describe, it, expect, beforeEach } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { TigerStudioSettings } from '../../components/TigerStudioSettings';

const printers = [
  {
    device_id: 'dev-p1s',
    name: 'P1S Tech',
    serial_number: '01P09C480803399',
    ip_address: '192.168.1.49',
    model: 'P1S',
    has_access_code: true,
    already_added: false,
    importable: true,
  },
  {
    device_id: 'dev-a1m',
    name: 'A1 minitech',
    serial_number: '0309DA4A0503102',
    ip_address: '192.168.1.215',
    model: 'A1 Mini',
    has_access_code: true,
    already_added: true,
    importable: false,
  },
];

describe('TigerStudioSettings', () => {
  let connected: boolean;
  let loginBody: unknown;
  let importBody: unknown;

  beforeEach(() => {
    connected = false;
    loginBody = undefined;
    importBody = undefined;
    server.use(
      http.get('/api/v1/tigertag/status', () =>
        HttpResponse.json({ connected, email: connected ? 'me@example.com' : null }),
      ),
      http.post('/api/v1/tigertag/login', async ({ request }) => {
        loginBody = await request.json();
        connected = true;
        return HttpResponse.json({ connected: true, email: 'me@example.com' });
      }),
      http.get('/api/v1/tigertag/printers', () => HttpResponse.json(printers)),
      http.post('/api/v1/tigertag/printers/import', async ({ request }) => {
        importBody = await request.json();
        return HttpResponse.json([
          { device_id: 'dev-p1s', name: 'P1S Tech', status: 'added', printer_id: 3, error: null },
        ]);
      }),
    );
  });

  it('signs in with email and password', async () => {
    const user = userEvent.setup();
    render(<TigerStudioSettings />);

    await user.type(await screen.findByPlaceholderText('TigerTag account email'), 'me@example.com');
    await user.type(screen.getByPlaceholderText('Password'), 'secret');
    await user.click(screen.getByRole('button', { name: 'Connect' }));

    await screen.findByText('Connected as me@example.com');
    expect(loginBody).toEqual({ email: 'me@example.com', password: 'secret' });
  });

  it('imports only the printers that are not in Bambuddy yet', async () => {
    connected = true;
    const user = userEvent.setup();
    render(<TigerStudioSettings />);

    await user.click(await screen.findByRole('button', { name: 'Import printers' }));
    const p1s = await screen.findByRole('checkbox', { name: /P1S Tech/ });
    const a1m = screen.getByRole('checkbox', { name: /A1 minitech/ });
    expect(a1m).toBeDisabled();

    await user.click(p1s);
    await user.click(screen.getByRole('button', { name: 'Import selected (1)' }));

    await waitFor(() => expect(importBody).toEqual({ device_ids: ['dev-p1s'] }));
    await screen.findByText('P1S Tech : added');
  });
});
