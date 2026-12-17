import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import capturedBody from '../../test/quick-test-android-config-error.json?raw';
import { quickDiagnostics } from '../../test/quickTestFixtures';
import { controlPlaneClient } from '../../api/controlPlaneClient';
import { QuickTestPage } from './QuickTestPage';

afterEach(() => vi.restoreAllMocks());

it('decodes the actual selected-device failure and displays it through shared Preflight without losing scope', async () => {
  const serial = 'selected-device';
  const goal = 'Open the application and verify its welcome page';
  const contextRequests: (string | null)[] = [];
  const fetch = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    if (init?.method && init.method !== 'GET') throw new Error('Unexpected mutation');
    const url = new URL(input instanceof Request ? input.url : String(input), 'http://localhost');
    if (url.pathname === '/api/control-plane/bootstrap') {
      return new Response(JSON.stringify({ apiVersion: '1.0', platforms: [{ id: 'android', label: 'Android' }], busy: false, activeTask: null }));
    }
    if (url.pathname !== '/api/control-plane/quick-test/context') throw new Error(`Unexpected request: ${url.pathname}`);
    expect(url.searchParams.get('platform')).toBe('android');
    const target = url.searchParams.get('targetId');
    contextRequests.push(target);
    if (target === serial) return new Response(capturedBody, { status: 200 });
    expect(target).toBeNull();
    // Controlled initial discovery; the fixture above represents the selected-device failure.
    return new Response(JSON.stringify({
      platform: 'android', targetId: null, canStart: true,
      choices: [
        { id: serial, label: 'Selected phone', selectable: true, status: 'ready' },
        { id: 'other-device', label: 'Other phone', selectable: true, status: 'ready' },
      ],
      checks: [], diagnostics: quickDiagnostics('android', null),
    }));
  });
  const start = vi.spyOn(controlPlaneClient, 'startQuickTest');
  const user = userEvent.setup();
  render(<QuickTestPage active />);
  await screen.findByRole('option', { name: 'Android' });
  await user.selectOptions(screen.getByRole('combobox', { name: 'Platform' }), 'android');
  await screen.findByRole('option', { name: 'Selected phone' });
  await user.type(screen.getByRole('textbox', { name: 'What do you want to test?' }), goal);
  await user.selectOptions(screen.getByRole('combobox', { name: 'Device' }), serial);
  await waitFor(() => expect(contextRequests).toContain(serial));

  const preflight = screen.getByRole('region', { name: 'Android environment' });
  await waitFor(() => {
    expect(within(preflight).getByRole('status')).toHaveTextContent('Platform configuration could not be loaded.');
    expect(screen.getByRole('combobox', { name: 'Device' })).toHaveValue(serial);
  });
  expect(preflight.closest('.composer-environment')).not.toBeNull();
  expect(screen.getByRole('option', { name: `${serial} — not checked` })).toBeDisabled();
  expect(preflight).toHaveTextContent('Check the saved Provider and platform installation.');
  expect(screen.queryByText('The Control Plane server returned an invalid response.')).not.toBeInTheDocument();
  expect(screen.queryByText('Environment checks do not match the selected platform or target.')).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Start Quick Test' })).toBeDisabled();
  expect(screen.getByRole('textbox', { name: 'What do you want to test?' })).toHaveValue(goal);
  const recheck = within(preflight).getByRole('button', { name: 'Recheck environment' });
  expect(recheck).toBeEnabled();
  await user.click(recheck);
  await waitFor(() => expect(contextRequests).toEqual([null, serial, serial]));
  await waitFor(() => expect(recheck).toBeEnabled());
  expect(screen.getByRole('combobox', { name: 'Device' })).toHaveValue(serial);
  expect(screen.getByRole('button', { name: 'Start Quick Test' })).toBeDisabled();
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(screen.queryByRole('listbox')).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Edit target configuration' })).not.toBeInTheDocument();
  expect(start).not.toHaveBeenCalled();
  expect(fetch.mock.calls.every(([, init]) => !init?.method || init.method === 'GET')).toBe(true);
});
