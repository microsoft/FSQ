import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { EntryApp } from './EntryApp';
import { controlPlaneClient } from '../api/controlPlaneClient';
import { quickDiagnostics } from '../test/quickTestFixtures';
import type { HistoryResponse, RunSnapshot } from '../api/types';

const idle = { apiVersion: '1', platforms: [{ id: 'web' as const, label: 'Web' }], busy: false, activeTask: null };
const noProvider = { configured: false as const, provider: null };
const json = (value: unknown) => new Response(JSON.stringify(value));
const emptyHistory: HistoryResponse = { platforms: ['web', 'android', 'windows', 'macos', 'ios'], filters: {}, matched_count: 0, returned_count: 0, truncated: false, runs: [], warnings: [] };

beforeEach(() => window.history.replaceState(null, '', '/'));
afterEach(() => vi.restoreAllMocks());

async function travel(direction: 'back' | 'forward' | number, hash: string) {
  await act(async () => {
    const event = new Promise<void>(resolve => window.addEventListener('popstate', () => resolve(), { once: true }));
    if (typeof direction === 'number') window.history.go(direction);
    else window.history[direction]();
    await event;
  });
  await waitFor(() => expect(window.location.hash).toBe(hash));
}

it('lands in one workbench shell, retains the prompt, and recovers the same live task after navigation', async () => {
  const task: RunSnapshot = {
    requestId: 'live-request', workflow: 'quick-test', platform: 'web', targetId: 'chrome', mode: 'explore',
    application: null, runId: null, status: 'preparing', source: { goal: 'Check the title' }, startedAt: '', completedAt: null,
    cancelRequested: false, events: [], activeStep: null, result: null, summary: 'Resolving target', screenshotRevision: 0,
    uiSnapshotRevision: 0, evidenceAvailable: false, reportAvailable: false, terminal: false, error: null,
  };
  let busy = false;
  const fetch = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const url = String(input);
    if (url.endsWith('/bootstrap')) return json(busy ? { ...idle, busy: true, activeTask: task } : idle);
    if (url.includes('/quick-test/context?')) {
      const targetId = new URL(url, 'http://localhost').searchParams.get('targetId');
      return json({ platform: 'web', targetId, canStart: true, checks: [], choices: [{ id: 'chrome', label: 'Chrome', selectable: true, status: 'ready' }], diagnostics: quickDiagnostics('web', targetId) });
    }
    if (url.endsWith('/config')) return json(noProvider);
    if (url.endsWith('/quick-test/runs') && init?.method === 'POST') { busy = true; return json({ requestId: task.requestId }); }
    if (url.endsWith('/runs/live-request')) return json(task);
    if (url.includes('/history')) return json(emptyHistory);
    throw new Error('Unexpected request: ' + url);
  });
  render(<EntryApp />);
  expect(screen.getAllByRole('main')).toHaveLength(1);
  const sidebar = screen.getByRole('complementary', { name: 'Control Plane sidebar' });
  const destinations = within(sidebar).getAllByRole('button').filter(button => button.textContent);
  expect(destinations.map(button => button.textContent)).toEqual(['Create / Run', 'Cases', 'Runs', 'Settings']);
  expect(sidebar.querySelectorAll('[aria-current="page"]')).toHaveLength(1);
  expect(within(sidebar).getByRole('button', { name: 'Create / Run' })).toHaveAttribute('aria-current', 'page');
  fireEvent.change(await screen.findByRole('combobox', { name: 'Platform' }), { target: { value: 'web' } });
  fireEvent.change(screen.getByLabelText('What do you want to test?'), { target: { value: task.source.goal } });
  fireEvent.click(screen.getByRole('button', { name: 'Settings' }));
  await screen.findByRole('button', { name: 'Add configuration' });
  await travel('back', '');
  expect(screen.getByLabelText('What do you want to test?')).toHaveValue(task.source.goal);
  await waitFor(() => expect(screen.getByRole('button', { name: 'Start Quick Test' })).toBeEnabled());
  fireEvent.click(screen.getByRole('button', { name: 'Start Quick Test' }));
  await screen.findByText('Preparing');
  fireEvent.click(screen.getByRole('button', { name: 'Runs' }));
  await screen.findByText('No Runs have been recorded.');
  expect(screen.getByRole('button', { name: 'Runs' })).toHaveAttribute('aria-current', 'page');
  await travel('back', '');
  expect(screen.getByText('Preparing')).toBeVisible();
  expect(screen.getByText('Resolving target')).toBeVisible();
  expect(screen.getByText(task.source.goal!)).toBeVisible();
  expect(fetch.mock.calls.filter(([url]) => String(url).endsWith('/quick-test/runs'))).toHaveLength(1);
  expect(fetch.mock.calls.map(([url]) => String(url)).filter(url => /workspaces|readiness|\/targets|\/cancel/.test(url))).toEqual([]);
});

it('guards real Settings drafts across backward history without replacing the report entry', async () => {
  vi.spyOn(controlPlaneClient, 'bootstrap').mockResolvedValue(idle);
  vi.spyOn(controlPlaneClient, 'config').mockResolvedValue(noProvider);
  vi.spyOn(controlPlaneClient, 'history').mockResolvedValue(emptyHistory);
  render(<EntryApp />);
  fireEvent.click(screen.getByRole('button', { name: 'Runs' }));
  await screen.findByText('No Runs have been recorded.');
  fireEvent.click(screen.getByRole('button', { name: 'Settings' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Add configuration' }));
  fireEvent.click(screen.getByRole('button', { name: /Azure OpenAI/ }));
  fireEvent.change(screen.getByLabelText('API key'), { target: { value: 'unsaved-key' } });
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
  await travel('back', '#quick-test/settings');
  expect(confirm).toHaveBeenCalledWith('Discard unsaved Provider changes?');
  expect(screen.getByLabelText('API key')).toHaveValue('unsaved-key');
  confirm.mockReturnValue(true);
  await travel('back', '#runs');
  expect(screen.getByRole('button', { name: 'Runs' })).toHaveAttribute('aria-current', 'page');
  await travel('forward', '#quick-test/settings');
  await screen.findByRole('button', { name: 'Add configuration' });
});

it.each(['#runs?platform=ios&run=ios-run&step=s1', '#runs?workspace=quick-test&platform=ios&run=ios-run&step=s1'])('opens persisted iOS evidence directly from %s', async hash => {
  window.history.replaceState(null, '', hash);
  const fetch = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const url = String(input);
    if (url.includes('/artifacts/')) return new Response('<hierarchy/>', { headers: { 'Content-Length': '12' } });
    if (url.endsWith('/exports') && init?.method === 'POST') {
      expect(JSON.parse(String(init.body))).toEqual({ format: 'html' });
      return json({ run_id: 'ios-run', platform: 'ios', export_id: 'export-1', format: 'html', warnings: [], files: [
        { file_id: 'report', name: 'report.html', mime_type: 'text/html', size_bytes: 12, download_url: '/api/control-plane/history/ios/ios-run/exports/export-1/files/report' },
      ] });
    }
    return json({ run_id: 'ios-run', platform: 'ios', warnings: [],
      report: { schema_version: 'fsq.report/v1', run: { run_id: 'ios-run', platform: 'ios', mode: 'explore', gate: { status: 'failed', reasons: [] } },
        source: {}, execution: { outcome: 'failed' }, verification: {}, evidence: {}, processing: {}, metrics: {}, lineage: {}, comparison: {}, warnings: [], logs: [], tool_calls: [],
        steps: [{ step_execution_id: 's1', action_name: 'Inspect iPhone', status: 'failed' }],
        artifacts: [{ artifact_id: 'tree', kind: 'ui_snapshot', step_execution_id: 's1', availability: 'available' }],
      },
    });
  });
  render(<EntryApp />);
  await screen.findByRole('heading', { name: 'ios-run' });
  expect(await screen.findByText('<hierarchy/>')).toBeVisible();
  expect(screen.getByRole('link', { name: 'Download artifact' })).toHaveAttribute('href', '/api/control-plane/history/ios/ios-run/artifacts/tree');
  expect(fetch.mock.calls.map(([url]) => String(url))).toEqual([
    '/api/control-plane/history/ios/ios-run', '/api/control-plane/history/ios/ios-run/artifacts/tree',
  ]);
  fireEvent.click(screen.getByRole('button', { name: 'Export report' }));
  expect(await screen.findByRole('link', { name: 'report.html · 12 bytes' })).toHaveAttribute('href', '/api/control-plane/history/ios/ios-run/exports/export-1/files/report');
});

it('rejects a foreign legacy scope without reading any persisted history', () => {
  window.history.replaceState(null, '', '#runs?workspace=other&platform=web&run=private');
  const fetch = vi.spyOn(globalThis, 'fetch');
  render(<EntryApp />);
  expect(screen.getByRole('alert')).toHaveTextContent('Invalid Run address');
  expect(fetch).not.toHaveBeenCalled();
});


it('keeps a recovered batch in Cases rather than attaching a single-Run stream', async () => {
  const activeTask = { requestId: 'batch-1', runId: null, targetId: null, application: null, platform: 'web', mode: 'strict', status: 'running', workflow: 'quick-test' };
  const batch = { batchId: 'batch-1', platform: 'web', status: 'running', terminal: false, cancelRequested: false, total: 2, completed: 1, passed: 1, failed: 0, inconclusive: 0, error: 0, skipped: 0, cases: [] };
  const fetch = vi.spyOn(globalThis, 'fetch').mockImplementation(async input => {
    const url = String(input);
    if (url.endsWith('/bootstrap')) return json({ ...idle, busy: true, activeTask });
    if (url.endsWith('/quick-test/replay-batch/batch-1')) return json(batch);
    if (url.endsWith('/quick-test/cases')) return json({ root: 'fsq-tests', cases: [], groups: [], truncated: false });
    throw new Error('Unexpected request: ' + url);
  });
  render(<EntryApp />);
  expect(await screen.findByText('Another task is using this server.')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Cases' }));
  expect(await screen.findByRole('progressbar', { name: 'Batch replay completion' })).toHaveAttribute('value', '1');
  expect(screen.getByRole('button', { name: 'Stop Batch' })).toBeEnabled();
  expect(fetch.mock.calls.map(([url]) => String(url)).filter(url => url.includes('/runs/') || url.endsWith('/replay-batch'))).toEqual([]);
});

it('explains a Sandbox batch rejected after admission without counting a failed Case', async () => {
  window.history.replaceState(null, '', '#quick-test/cases');
  const activeTask = { requestId: 'wsb-batch', runId: null, targetId: null, application: null, platform: 'windows', mode: 'strict', status: 'running', workflow: 'quick-test' };
  const item = { casePath: 'fsq-tests/windows/smoke.fsq.yaml', caseName: 'Smoke', caseId: 'smoke', platform: 'windows', status: 'pending', runId: null };
  const batch = { batchId: 'wsb-batch', platform: 'windows', status: 'running', terminal: false, cancelRequested: false, total: 1, completed: 0, passed: 0, failed: 0, inconclusive: 0, error: 0, skipped: 0, cases: [item] };
  const errorDetail = { code: 'run.source_changed', message: 'Case source changed after it was selected for replay.', action: 'Review the current Case and submit a new request.' };
  let polls = 0;
  vi.spyOn(globalThis, 'fetch').mockImplementation(async input => {
    const url = String(input);
    if (url.endsWith('/bootstrap')) return json({ ...idle, busy: true, activeTask });
    if (url.endsWith('/quick-test/replay-batch/wsb-batch')) return json(++polls === 1 ? batch : { ...batch, status: 'error', terminal: true, summary: errorDetail.message, errorDetail });
    if (url.endsWith('/quick-test/cases')) return json({ root: 'fsq-tests', cases: [], groups: [], truncated: false });
    throw new Error('Unexpected request: ' + url);
  });
  render(<EntryApp />);
  expect(await screen.findByRole('button', { name: 'Stop Batch' })).toBeVisible();
  const progress = within(screen.getByRole('region', { name: 'Batch replay progress' }));
  const alert = await progress.findByRole('alert');
  expect(alert).toHaveTextContent(errorDetail.message);
  expect(alert).toHaveTextContent(errorDetail.action);
  expect(progress.getByText('Not run')).toBeVisible();
  expect(progress.getByText('0 failed')).toBeVisible();
  expect(progress.queryByRole('button', { name: /Retry Failed/ })).not.toBeInTheDocument();
});

it('blocks navigation during Provider save and retains the draft when the result is unknown', async () => {
  vi.spyOn(controlPlaneClient, 'bootstrap').mockResolvedValue(idle);
  vi.spyOn(controlPlaneClient, 'history').mockResolvedValue(emptyHistory);
  vi.spyOn(controlPlaneClient, 'config').mockResolvedValueOnce(noProvider).mockRejectedValue(new Error('Cannot read current configuration'));
  vi.spyOn(controlPlaneClient, 'openaiModels').mockResolvedValue({ models: [{ id: 'gpt-5.2', name: 'gpt-5.2' }] });
  let rejectSave!: (error: Error) => void;
  const save = vi.spyOn(controlPlaneClient, 'saveOpenAIConfig').mockImplementation(() => new Promise((_resolve, reject) => { rejectSave = reject; }));
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
  render(<EntryApp />);
  fireEvent.click(screen.getByRole('button', { name: 'Runs' }));
  await screen.findByText('No Runs have been recorded.');
  fireEvent.click(screen.getByRole('button', { name: 'Settings' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Add configuration' }));
  fireEvent.click(screen.getByRole('button', { name: 'OpenAI official API' }));
  fireEvent.change(screen.getByLabelText('API key'), { target: { value: 'candidate-key' } });
  fireEvent.click(screen.getByRole('button', { name: 'Load models' }));
  await screen.findByRole('option', { name: 'gpt-5.2' });
  fireEvent.change(screen.getByRole('combobox', { name: 'Model' }), { target: { value: 'gpt-5.2' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));
  expect(screen.getByRole('button', { name: 'Runs' })).toBeDisabled();
  await travel('back', '#quick-test/settings');
  expect(confirm).not.toHaveBeenCalled();
  await act(async () => rejectSave(new Error('Response lost')));
  await screen.findByText('Current configuration is unavailable. Changes remain blocked.');
  fireEvent.click(screen.getByRole('button', { name: 'Runs' }));
  expect(confirm).toHaveBeenLastCalledWith('The save result is unknown. Leaving does not cancel it. Continue?');
  expect(screen.getByLabelText('API key')).toHaveValue('candidate-key');
  expect(save).toHaveBeenCalledTimes(1);
});

it('filters the unified list to iOS and restores the address through Back and Forward', async () => {
  window.history.replaceState(null, '', '#runs');
  const fetch = vi.spyOn(globalThis, 'fetch').mockImplementation(async input => {
    const url = new URL(String(input), 'http://localhost');
    if (url.pathname !== '/api/control-plane/history') throw new Error('Unexpected request: ' + url.pathname);
    if (url.searchParams.get('platform') !== 'ios') return json(emptyHistory);
    return json({ ...emptyHistory, platforms: ['ios'], matched_count: 1, returned_count: 1, runs: [{ run_id: 'phone-run', platform: 'ios', mode: 'strict', status: 'failed', warnings: [] }] });
  });
  render(<EntryApp />);
  await screen.findByText('No Runs have been recorded.');
  const platform = screen.getByRole('combobox', { name: 'Platform' });
  expect(within(platform).getAllByRole('option').map(option => (option as HTMLOptionElement).value)).toEqual(['', 'android', 'ios', 'web', 'windows', 'macos']);
  fireEvent.change(platform, { target: { value: 'ios' } });
  expect(await screen.findByRole('link', { name: 'phone-run' })).toHaveAttribute('href', '#runs?platform=ios&run=phone-run');
  expect(fetch.mock.calls[1][0]).toBe('/api/control-plane/history?platform=ios&limit=20');
  await travel('back', '#runs');
  expect(platform).toHaveValue('');
  await travel('forward', '#runs?platform=ios');
  expect(platform).toHaveValue('ios');
});
