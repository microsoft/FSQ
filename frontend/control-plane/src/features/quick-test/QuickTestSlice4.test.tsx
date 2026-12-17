import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { EntryApp } from '../../app/EntryApp';

function jsonResponse(payload: unknown, status = 200) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

class FakeEventSource {
  static instances: FakeEventSource[] = [];
  url: string;
  listeners = new Map<string, ((event: MessageEvent) => void)[]>();
  onerror: (() => void) | null = null;
  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }
  addEventListener(type: string, listener: (event: MessageEvent) => void) {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]);
  }
  emit(type: string, data: unknown) {
    const event = new MessageEvent(type, { data: JSON.stringify(data) });
    for (const listener of this.listeners.get(type) ?? []) listener(event);
  }
  close() {}
}
function detail(status: string, message: string) {
  return { status, code: null, message, action: '' };
}

function windowsContext(ready = true) {
  const st = ready ? 'ready' : 'unavailable';
  return {
    platform: 'windows',
    targetId: null,
    choices: [],
    checks: [],
    diagnostics: {
      platformId: 'windows',
      status: st,
      checkedAt: '2026-12-01T00:00:00Z',
      platform: detail(st, 'Windows ready'),
      provider: detail('ready', 'Provider ready'),
      target: detail(st, 'Desktop ready'),
      strict: detail(st, 'Strict ready'),
      checks: {
        configuration: detail(st, 'Windows ready'),
        runtime: detail(st, 'WinAppDriver ready'),
        target_configuration: detail(st, 'Target ready'),
        target_availability: detail(st, 'Desktop ready'),
        strict_core: detail(st, 'Strict ready'),
        provider: detail('ready', 'Provider ready'),
        suggestion_analyzer: detail('ready', 'Suggestion ready'),
        dynamic_agent: detail('ready', 'Agent ready'),
      },
      prerequisites: [],
      commands: {
        prepare: detail(st, 'Ready'),
        caseCreate: detail(st, 'Ready'),
        caseTest: detail(st, 'Ready'),
        caseTestSuggest: detail(st, 'Ready'),
      },
    },
    canStart: ready,
  };
}

function passingExploreSnapshot(requestId: string) {
  return {
    requestId,
    runId: 'run-explore-1',
    platform: 'windows',
    targetId: null,
    application: 'msedge.exe',
    mode: 'explore',
    workflow: 'quick-test',
    status: 'success',
    terminal: true,
    startedAt: '2026-12-01T00:00:00Z',
    completedAt: '2026-12-01T00:00:24Z',
    cancelRequested: false,
    source: {
      goal: 'Open Edge Canary and check settings',
      app: 'edge-canary',
      sandbox: 'wsb',
    },
    activeStep: null,
    summary: 'Passed',
    events: [],
    screenshotRevision: 0,
    uiSnapshotRevision: 0,
    evidenceAvailable: false,
    reportAvailable: true,
    recordingDraft: false,
    result: {
      status: 'success',
      durationMs: 24300,
      hasRecordedCase: true,
      recordedYaml: 'schemaVersion: fsq.ai-test/v1\nname: edge_canary\nplatform: windows\nappId: msedge.exe\n---\n- waitMs: 10\n',
    },
    error: null,
  };
}

function passingReplaySnapshot(requestId: string) {
  return {
    requestId,
    runId: 'run-replay-1',
    platform: 'windows',
    targetId: null,
    application: 'msedge.exe',
    mode: 'strict',
    workflow: 'quick-test',
    status: 'success',
    terminal: true,
    startedAt: '2026-12-01T00:01:00Z',
    completedAt: '2026-12-01T00:01:06Z',
    cancelRequested: false,
    source: {
      casePath: 'fsq-tests/windows/browser/edge-canary-settings.fsq.yaml',
      caseYaml: 'schemaVersion: fsq.ai-test/v1\nname: edge_canary\nplatform: windows\nappId: msedge.exe\n---\n- waitMs: 10\n',
      baselineRunId: 'run-explore-1',
      baselineDurationMs: 24300,
    },
    activeStep: null,
    summary: 'Passed replay',
    events: [],
    screenshotRevision: 0,
    uiSnapshotRevision: 0,
    evidenceAvailable: false,
    reportAvailable: true,
    result: {
      status: 'success',
      durationMs: 6800,
      baselineDurationMs: 24300,
      baselineRunId: 'run-explore-1',
      caseYaml: 'schemaVersion: fsq.ai-test/v1\nname: edge_canary\nplatform: windows\nappId: msedge.exe\n---\n- waitMs: 10\n',
    },
    error: null,
  };
}

afterEach(() => {
  cleanup();
  FakeEventSource.instances = [];
  window.localStorage.clear();
  window.location.hash = '';
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe('Quick Test Slice 4 UI', () => {
  it('supports unified navigation, Windows presets + WSB, Advanced preview, Case YAML tab, Save Case modal, and Replay comparison bar', async () => {
    window.location.hash = '#quick-test';
    const fetchCalls: { url: string; method: string; body?: unknown }[] = [];
    let saveAttempt = 0;

    vi.stubGlobal('EventSource', FakeEventSource);
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      const body = typeof init?.body === 'string' ? JSON.parse(init.body) : undefined;
      fetchCalls.push({ url, method, body });

      if (url.endsWith('/api/control-plane/bootstrap')) {
        return jsonResponse({
          apiVersion: '1.0',
          platforms: [
            { id: 'windows', label: 'Windows' },
            { id: 'macos', label: 'macOS' },
          ],
          quickTestPlatforms: [
            { id: 'windows', label: 'Windows' },
            { id: 'macos', label: 'macOS' },
          ],
          busy: false,
          activeTask: null,
        });
      }
      if (url.includes('/api/control-plane/quick-test/context')) {
        return jsonResponse(windowsContext(true));
      }
      if (url.endsWith('/api/control-plane/quick-test/runs') && method === 'POST') {
        return jsonResponse({ requestId: 'req-explore-1' }, 202);
      }
      if (url.endsWith('/api/control-plane/quick-test/name-suggestion') && method === 'POST') {
        return jsonResponse({
          suggested: true,
          module: 'browser',
          slug: 'edge-canary-settings',
          path: 'fsq-tests/windows/browser/edge-canary-settings.fsq.yaml',
        });
      }
      if (url.endsWith('/api/control-plane/quick-test/save-case') && method === 'POST') {
        saveAttempt += 1;
        if (saveAttempt === 1) {
          return jsonResponse({
            code: 'case_publication_conflict',
            message: 'Case file already exists with different contents.',
            action: 'Choose another case name or module.',
          }, 409);
        }
        return jsonResponse({
          status: 'created',
          path: 'fsq-tests/windows/browser/edge-canary-settings.fsq.yaml',
          module: 'browser',
          slug: 'edge-canary-settings',
          platform: 'windows',
          projectConfigUpdated: Boolean(body?.updateProjectConfig),
          message: 'Saved Case successfully.',
        }, 201);
      }
      if (url.endsWith('/api/control-plane/quick-test/replay') && method === 'POST') {
        return jsonResponse({ requestId: 'req-replay-1' }, 202);
      }
      if (url.includes('/api/control-plane/quick-test/cases')) {
        return jsonResponse({
          root: 'fsq-tests',
          truncated: false,
          cases: [
            {
              path: 'fsq-tests/windows/browser/edge-canary-settings.fsq.yaml',
              platform: 'windows',
              module: 'browser',
              slug: 'edge-canary-settings',
              name: 'edge_canary',
              description: null,
              appId: 'msedge.exe',
              commandCount: 1,
              requiresAiAssertion: false,
              validationStatus: 'validated',
              selectable: true,
              diagnostics: [],
              yamlPreview: 'schemaVersion: fsq.ai-test/v1\nname: edge_canary\nplatform: windows\n',
            },
          ],
          groups: [
            {
              platform: 'windows',
              module: 'browser',
              cases: [
                {
                  path: 'fsq-tests/windows/browser/edge-canary-settings.fsq.yaml',
                  platform: 'windows',
                  module: 'browser',
                  slug: 'edge-canary-settings',
                  name: 'edge_canary',
                  description: null,
                  appId: 'msedge.exe',
                  commandCount: 1,
                  requiresAiAssertion: false,
                  validationStatus: 'validated',
                  selectable: true,
                  diagnostics: [],
                  yamlPreview: 'schemaVersion: fsq.ai-test/v1\nname: edge_canary\nplatform: windows\n',
                },
              ],
            },
          ],
        });
      }
      if (url.includes('/api/control-plane/runs/req-explore-1')) {
        return jsonResponse(passingExploreSnapshot('req-explore-1'));
      }
      if (url.includes('/api/control-plane/runs/req-replay-1')) {
        return jsonResponse(passingReplaySnapshot('req-replay-1'));
      }
      return jsonResponse({}, 404);
    }));

    render(<EntryApp />);

    // Four destinations in the shared shell
    const navButtons = await screen.findAllByRole('button', { name: /^(Create \/ Run|Cases|Runs|Settings)$/ });
    expect(navButtons.map(btn => btn.textContent?.trim())).toEqual(['Create / Run', 'Cases', 'Runs', 'Settings']);
    expect(navButtons[0].getAttribute('aria-current')).toBe('page');

    // Select Windows platform -> Windows target preset & WSB checkbox appear
    await screen.findByRole('option', { name: 'Windows' });
    const platformSelect = screen.getByLabelText('Platform');
    fireEvent.change(platformSelect, { target: { value: 'windows' } });

    const presetSelect = await screen.findByLabelText('Target preset');
    fireEvent.change(presetSelect, { target: { value: 'edge-canary' } });

    const wsbCheckbox = await screen.findByLabelText(/Run inside Windows Sandbox/i);
    await waitFor(() => expect((wsbCheckbox as HTMLInputElement).disabled).toBe(false));
    fireEvent.click(wsbCheckbox);

    const goalBox = screen.getByLabelText('What do you want to test?');
    fireEvent.change(goalBox, { target: { value: 'Open Edge Canary and check settings' } });

    // Advanced Spec & CLI Preview
    fireEvent.click(screen.getByRole('button', { name: /Advanced: Spec & CLI Preview/i }));
    expect(
      await screen.findByText(
        'fsq case create --save=false --platform windows --app edge-canary --sandbox wsb --goal "Open Edge Canary and check settings"',
      ),
    ).toBeTruthy();

    // Start Quick Test
    const startBtn = screen.getByRole('button', { name: 'Start Quick Test' });
    await waitFor(() => expect((startBtn as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(startBtn);

    await waitFor(() => expect(FakeEventSource.instances.length).toBe(1));
    const startCall = fetchCalls.find(call => call.url.endsWith('/api/control-plane/quick-test/runs'));
    expect(startCall?.body).toEqual({
      platform: 'windows',
      goal: 'Open Edge Canary and check settings',
      app: 'edge-canary',
      sandbox: 'wsb',
    });

    // Emit passing snapshot
    FakeEventSource.instances[0].emit('snapshot', passingExploreSnapshot('req-explore-1'));

    // Case YAML tab is present and renders recorded YAML
    const caseYamlTab = await screen.findByRole('tab', { name: 'Case YAML' });
    fireEvent.click(caseYamlTab);
    expect(await screen.findByText(/schemaVersion: fsq\.ai-test\/v1/i)).toBeTruthy();
    // Open Save Case modal -> prefills LLM suggestion -> handles 409 conflict inline -> retry succeeds
    const saveCaseBtn = await screen.findByRole('button', { name: 'Save Case' });
    fireEvent.click(saveCaseBtn);

    const moduleInput = await screen.findByLabelText('Module');
    const slugInput = await screen.findByLabelText('Case name');
    await waitFor(() => {
      expect((moduleInput as HTMLInputElement).value).toBe('browser');
      expect((slugInput as HTMLInputElement).value).toBe('edge-canary-settings');
    });

    const fsqYamlCheckbox = screen.getByLabelText(/Save target & sandbox defaults to fsq.yaml/i) as HTMLInputElement;
    expect(fsqYamlCheckbox.checked).toBe(false);
    fireEvent.click(fsqYamlCheckbox);

    const modalSaveBtn = screen.getAllByRole('button', { name: 'Save Case' })[1];
    fireEvent.click(modalSaveBtn);

    // 409 conflict shown inline and form inputs preserved
    expect(await screen.findByText(/Case file already exists with different contents/i)).toBeTruthy();
    expect((moduleInput as HTMLInputElement).value).toBe('browser');
    expect((slugInput as HTMLInputElement).value).toBe('edge-canary-settings');

    // Retry save -> succeeds and closes modal
    fireEvent.click(modalSaveBtn);
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(await screen.findByText(/Saved Case successfully/i)).toBeTruthy();

    // Trigger Replay Case -> emits strict replay snapshot -> comparison bar renders
    const replayBtn = screen.getAllByRole('button', { name: 'Replay Case' })[0];
    fireEvent.click(replayBtn);

    await waitFor(() => expect(FakeEventSource.instances.length).toBe(2));
    FakeEventSource.instances[1].emit('snapshot', passingReplaySnapshot('req-replay-1'));

    const comparisonBar = await screen.findByLabelText('Explore to Strict Replay timing comparison');
    expect(comparisonBar.textContent).toContain('24.3s');
    expect(comparisonBar.textContent).toContain('6.8s');

    // Browse the project Case list and YAML preview
    fireEvent.click(screen.getByRole('button', { name: 'Cases' }));
    expect(await screen.findByText('Project Cases')).toBeTruthy();
    expect(await screen.findByLabelText('Saved Case YAML')).toBeTruthy();
  });

  it('F-07: emits non-publishing case create CLI flags and strict QuickTestSpec JSON across presets, custom exe, and web/mobile targets', async () => {
    window.location.hash = '#quick-test';
    vi.stubGlobal('EventSource', FakeEventSource);
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), 'http://localhost');
      if (url.pathname === '/api/control-plane/bootstrap') {
        return jsonResponse({
          apiVersion: '1.0',
          platforms: [
            { id: 'android', label: 'Android' },
            { id: 'web', label: 'Web' },
            { id: 'windows', label: 'Windows' },
            { id: 'macos', label: 'macOS' },
          ],
          quickTestPlatforms: [
            { id: 'android', label: 'Android' },
            { id: 'web', label: 'Web' },
            { id: 'windows', label: 'Windows' },
            { id: 'macos', label: 'macOS' },
          ],
          busy: false,
          activeTask: null,
        });
      }
      if (url.pathname === '/api/control-plane/quick-test/context') {
        const platform = url.searchParams.get('platform') ?? 'windows';
        const targetId = url.searchParams.get('targetId');
        if (platform === 'windows') {
          return jsonResponse(windowsContext(true));
        }
        const base = windowsContext(Boolean(targetId));
        const choiceId = platform === 'web' ? 'msedge' : 'emulator-5554';
        const choiceLabel = platform === 'web' ? 'Microsoft Edge' : 'Pixel 8';
        return jsonResponse({
          ...base,
          platform,
          targetId: targetId ?? null,
          choices: [{ id: choiceId, label: choiceLabel, selectable: true, status: 'ready' }],
          diagnostics: {
            ...base.diagnostics,
            platformId: platform,
            ...(platform === 'android' ? { targetId: targetId ?? null } : {}),
          },
          canStart: Boolean(targetId),
        });
      }
      return jsonResponse({}, 404);
    }));

    const { container } = render(<EntryApp />);

    const platformSelect = await screen.findByLabelText('Platform');
    fireEvent.click(screen.getByRole('button', { name: /Advanced: Spec & CLI Preview/i }));

    const getPreviewBlocks = () => {
      const blocks = container.querySelectorAll('#quick-test-advanced-panel pre code');
      expect(blocks.length).toBe(2);
      return {
        cli: blocks[0].textContent ?? '',
        specText: blocks[1].textContent ?? '',
        spec: JSON.parse(blocks[1].textContent ?? '{}') as Record<string, unknown>,
      };
    };

    // Initial unselected platform defaults preview to windows with --goal and strict QuickTestSpec
    expect(getPreviewBlocks().cli).toBe('fsq case create --save=false --platform windows --goal "Describe your test goal"');
    expect(getPreviewBlocks().spec).toEqual({
      platform: 'windows',
      goal: '<goal>',
      save_case: false,
    });

    // Windows preset + WSB
    await screen.findByRole('option', { name: 'Windows' });
    fireEvent.change(platformSelect, { target: { value: 'windows' } });
    const wsbCheckbox = await screen.findByLabelText(/Run inside Windows Sandbox/i);
    await waitFor(() => expect((wsbCheckbox as HTMLInputElement).disabled).toBe(false));
    fireEvent.change(screen.getByLabelText('Target preset'), { target: { value: 'edge-canary' } });
    fireEvent.click(wsbCheckbox);
    fireEvent.change(screen.getByLabelText('What do you want to test?'), {
      target: { value: 'Open Edge Canary and check version' },
    });

    await waitFor(() => {
      const preview = getPreviewBlocks();
      expect(preview.cli).toBe(
        'fsq case create --save=false --platform windows --app edge-canary --sandbox wsb --goal "Open Edge Canary and check version"',
      );
      expect(preview.spec).toEqual({
        platform: 'windows',
        goal: 'Open Edge Canary and check version',
        save_case: false,
        target: { app_id: 'edge-canary' },
        sandbox: { backend: 'wsb' },
      });
      expect(preview.specText).not.toContain('schemaVersion');
      expect(preview.specText).not.toContain('"provider"');
    });

    // Windows custom .exe path -> target.app_path
    fireEvent.change(screen.getByLabelText('Target preset'), { target: { value: 'custom' } });
    fireEvent.change(await screen.findByLabelText('Custom executable path'), {
      target: { value: './build/MyApp.exe' },
    });
    expect(getPreviewBlocks().cli).toBe(
      'fsq case create --save=false --platform windows --app ./build/MyApp.exe --sandbox wsb --goal "Open Edge Canary and check version"',
    );
    expect(getPreviewBlocks().spec).toEqual({
      platform: 'windows',
      goal: 'Open Edge Canary and check version',
      save_case: false,
      target: { app_path: './build/MyApp.exe' },
      sandbox: { backend: 'wsb' },
    });

    // Web browser selection -> --target-id (never --browser) and target.device_id (no sandbox)
    fireEvent.change(platformSelect, { target: { value: 'web' } });
    await waitFor(() => {
      const preview = getPreviewBlocks();
      expect(preview.cli).toBe(
        'fsq case create --save=false --platform web --target-id msedge --goal "Open Edge Canary and check version"',
      );
      expect(preview.cli).not.toContain('--browser');
      expect(preview.cli).not.toContain('--sandbox');
      expect(preview.spec).toEqual({
        platform: 'web',
        goal: 'Open Edge Canary and check version',
        save_case: false,
        target: { device_id: 'msedge' },
      });
      expect(preview.specText).not.toContain('targetId');
    });

    // Android device selection -> --target-id (never --device) and target.device_id
    fireEvent.change(platformSelect, { target: { value: 'android' } });
    await waitFor(() => {
      const preview = getPreviewBlocks();
      expect(preview.cli).toBe(
        'fsq case create --save=false --platform android --target-id emulator-5554 --goal "Open Edge Canary and check version"',
      );
      expect(preview.cli).not.toContain('--device');
      expect(preview.spec).toEqual({
        platform: 'android',
        goal: 'Open Edge Canary and check version',
        save_case: false,
        target: { device_id: 'emulator-5554' },
      });
    });
  });

  it('F-08: keeps WSB checkbox enabled, retains --sandbox wsb preview, and disables Start Quick Test while WSB context refresh is pending', async () => {
    window.location.hash = '#quick-test';
    let resolveWsbContext!: (response: Response) => void;
    const pendingWsbContext = new Promise<Response>(resolve => {
      resolveWsbContext = resolve;
    });
    let wsbCallCount = 0;

    vi.stubGlobal('EventSource', FakeEventSource);
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), 'http://localhost');
      if (url.pathname === '/api/control-plane/bootstrap') {
        return jsonResponse({
          apiVersion: '1.0',
          platforms: [{ id: 'windows', label: 'Windows' }],
          quickTestPlatforms: [{ id: 'windows', label: 'Windows' }],
          busy: false,
          activeTask: null,
        });
      }
      if (url.pathname === '/api/control-plane/quick-test/context') {
        if (url.searchParams.get('sandbox') === 'wsb') {
          wsbCallCount += 1;
          if (wsbCallCount === 1) {
            return pendingWsbContext;
          }
          // Second WSB check simulates WSB prerequisites unavailable while host configuration is ready
          const unavailableWsb = windowsContext(true);
          unavailableWsb.canStart = false;
          unavailableWsb.diagnostics.status = 'unavailable';
          unavailableWsb.diagnostics.commands.prepare = detail('unavailable', 'wsb.exe not enabled');
          return jsonResponse(unavailableWsb);
        }
        return jsonResponse(windowsContext(true));
      }
      return jsonResponse({}, 404);
    }));

    const { container } = render(<EntryApp />);

    await screen.findByRole('option', { name: 'Windows' });
    const platformSelect = screen.getByLabelText('Platform');
    fireEvent.change(platformSelect, { target: { value: 'windows' } });
    fireEvent.change(screen.getByLabelText('What do you want to test?'), {
      target: { value: 'Open Notepad and type hello' },
    });
    fireEvent.click(screen.getByRole('button', { name: /Advanced: Spec & CLI Preview/i }));

    const wsbCheckbox = (await screen.findByLabelText(/Run inside Windows Sandbox/i)) as HTMLInputElement;
    const startBtn = screen.getByRole('button', { name: 'Start Quick Test' }) as HTMLButtonElement;
    await waitFor(() => {
      expect(wsbCheckbox.disabled).toBe(false);
      expect(startBtn.disabled).toBe(false);
    });

    // Toggle WSB ON while second context fetch (sandbox=wsb) remains pending
    fireEvent.click(wsbCheckbox);
    expect(wsbCallCount).toBe(1);
    expect(wsbCheckbox.checked).toBe(true);
    expect(wsbCheckbox.disabled).toBe(false);
    expect(startBtn.disabled).toBe(true);

    const blocksWhilePending = container.querySelectorAll('#quick-test-advanced-panel pre code');
    expect(blocksWhilePending[0].textContent).toContain('--sandbox wsb');
    expect(JSON.parse(blocksWhilePending[1].textContent ?? '{}')).toMatchObject({
      sandbox: { backend: 'wsb' },
    });

    // Resolve pending WSB context -> Start Quick Test re-enables
    await act(async () => {
      resolveWsbContext(jsonResponse(windowsContext(true)));
    });
    await waitFor(() => expect(startBtn.disabled).toBe(false));
    expect(wsbCheckbox.disabled).toBe(false);

    // If WSB prerequisites fail on recheck while host Windows configuration is ready, WSB checkbox stays enabled so user can uncheck it
    fireEvent.click(screen.getByRole('button', { name: 'Recheck environment' }));
    await screen.findByText('wsb.exe not enabled');
    expect(wsbCallCount).toBe(2);
    expect(startBtn.disabled).toBe(true);
    expect(wsbCheckbox.disabled).toBe(false);
    fireEvent.click(wsbCheckbox);
    expect(wsbCheckbox.checked).toBe(false);
    await waitFor(() => expect(startBtn.disabled).toBe(false));
  });

  it('F-09: renders saved Case path exactly once inside <code> when save-case message embeds the path', async () => {
    window.location.hash = '#quick-test';
    const savedPath = 'fsq-tests/windows/smoke/edge.fsq.yaml';

    vi.stubGlobal('EventSource', FakeEventSource);
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      if (url.endsWith('/api/control-plane/bootstrap')) {
        return jsonResponse({
          apiVersion: '1.0',
          platforms: [{ id: 'windows', label: 'Windows' }],
          quickTestPlatforms: [{ id: 'windows', label: 'Windows' }],
          busy: false,
          activeTask: null,
        });
      }
      if (url.includes('/api/control-plane/quick-test/context')) {
        return jsonResponse(windowsContext(true));
      }
      if (url.endsWith('/api/control-plane/quick-test/runs') && method === 'POST') {
        return jsonResponse({ requestId: 'req-f09' }, 202);
      }
      if (url.endsWith('/api/control-plane/quick-test/name-suggestion') && method === 'POST') {
        return jsonResponse({
          suggested: true,
          module: 'smoke',
          slug: 'edge',
          path: savedPath,
        });
      }
      if (url.endsWith('/api/control-plane/quick-test/save-case') && method === 'POST') {
        return jsonResponse({
          status: 'created',
          path: savedPath,
          module: 'smoke',
          slug: 'edge',
          platform: 'windows',
          projectConfigUpdated: true,
          message: `Saved Case to ${savedPath}.`,
        }, 201);
      }
      if (url.includes('/api/control-plane/runs/req-f09')) {
        return jsonResponse(passingExploreSnapshot('req-f09'));
      }
      return jsonResponse({}, 404);
    }));

    const { container } = render(<EntryApp />);

    await screen.findByRole('option', { name: 'Windows' });
    fireEvent.change(screen.getByLabelText('Platform'), { target: { value: 'windows' } });
    fireEvent.change(screen.getByLabelText('What do you want to test?'), {
      target: { value: 'Open Edge and check start page' },
    });
    const startBtn = screen.getByRole('button', { name: 'Start Quick Test' }) as HTMLButtonElement;
    await waitFor(() => expect(startBtn.disabled).toBe(false));
    fireEvent.click(startBtn);

    await waitFor(() => expect(FakeEventSource.instances.length).toBe(1));
    act(() => {
      FakeEventSource.instances[0].emit('snapshot', passingExploreSnapshot('req-f09'));
    });

    fireEvent.click(await screen.findByRole('button', { name: 'Save Case' }));
    const dialog = screen.getByRole('dialog', { name: 'Save Case' });
    const form = within(dialog);
    await waitFor(() => {
      expect(form.getByLabelText('Module')).toHaveValue('smoke');
      expect(form.getByLabelText('Case name')).toHaveValue('edge');
    });
    fireEvent.click(form.getByRole('button', { name: 'Save Case' }));

    await waitFor(() => {
      expect(dialog).not.toBeInTheDocument();
      const banner = container.querySelector('.quick-test-saved-banner');
      expect(banner).toBeInTheDocument();
      expect(banner?.querySelector('code')?.textContent).toBe(savedPath);
      const occurrences = (banner?.textContent ?? '').split(savedPath).length - 1;
      expect(occurrences).toBe(1);
      expect(banner?.textContent).toContain('Updated fsq.yaml defaults.');
      expect(banner?.querySelector('button')?.textContent).toContain('Replay Case');
    });
  });

  it('Phase 2 Slice 4: supports module select-all, Replay Selected/Filtered, summary table, Stop Batch, and Retry Failed', async () => {
    const batchPayloads: Array<Record<string, unknown>> = [];
    let batchCall = 0;

    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString();
      const method = (init?.method ?? 'GET').toUpperCase();
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      if (url.endsWith('/api/control-plane/bootstrap')) {
        return jsonResponse({ version: 1, activeTask: null });
      }
      if (url.includes('/api/control-plane/quick-test/cases')) {
        const c1 = {
          path: 'fsq-tests/windows/auth/login.fsq.yaml',
          platform: 'windows',
          module: 'auth',
          slug: 'login',
          name: 'Login',
          description: null,
          appId: 'notepad',
          commandCount: 2,
          requiresAiAssertion: false,
          validationStatus: 'validated',
          selectable: true,
          diagnostics: [],
          yamlPreview: 'schemaVersion: fsq.ai-test/v1\nname: Login\nplatform: windows\n',
        };
        const c2 = {
          path: 'fsq-tests/windows/auth/logout.fsq.yaml',
          platform: 'windows',
          module: 'auth',
          slug: 'logout',
          name: 'Logout',
          description: null,
          appId: 'notepad',
          commandCount: 2,
          requiresAiAssertion: false,
          validationStatus: 'validated',
          selectable: true,
          diagnostics: [],
          yamlPreview: 'schemaVersion: fsq.ai-test/v1\nname: Logout\nplatform: windows\n',
        };
        return jsonResponse({
          root: 'fsq-tests',
          truncated: false,
          cases: [c1, c2],
          groups: [{ platform: 'windows', module: 'auth', cases: [c1, c2] }],
        });
      }
      if (url.endsWith('/api/control-plane/quick-test/replay-batch') && method === 'POST') {
        batchCall += 1;
        batchPayloads.push(body);
        if (batchCall === 1) {
          return jsonResponse({
            batchId: 'batch-1',
            platform: 'windows',
            status: 'failed',
            terminal: true,
            cancelRequested: false,
            failFast: false,
            sandbox: null,
            total: 2,
            completed: 2,
            passed: 1,
            failed: 1,
            inconclusive: 0,
            error: 0,
            skipped: 0,
            durationMs: 120,
            startedAt: '2026-12-02T00:00:00Z',
            completedAt: '2026-12-02T00:00:01Z',
            currentCasePath: null,
            currentIndex: null,
            suiteId: 'suite-1',
            suiteResultPath: '/tmp/suite-1/suite-result.json',
            summary: 'Batch replay failed: 1/2 passed.',
            cases: [
              { casePath: 'fsq-tests/windows/auth/login.fsq.yaml', caseName: 'Login', caseId: 'login', platform: 'windows', status: 'success', runId: 'r1', reportPath: '/tmp/r1/report.html', durationMs: 50, diagnosisSummary: null, errorMessage: null, warnings: [] },
              { casePath: 'fsq-tests/windows/auth/logout.fsq.yaml', caseName: 'Logout', caseId: 'logout', platform: 'windows', status: 'failed', runId: 'r2', reportPath: '/tmp/r2/report.html', durationMs: 70, diagnosisSummary: 'Logout button missing', errorMessage: 'Logout button missing', warnings: [] },
            ],
            warnings: [],
          }, 202);
        }
        return jsonResponse({
          batchId: 'batch-2',
          platform: 'windows',
          status: 'success',
          terminal: true,
          cancelRequested: false,
          failFast: false,
          sandbox: null,
          total: 1,
          completed: 1,
          passed: 1,
          failed: 0,
          inconclusive: 0,
          error: 0,
          skipped: 0,
          durationMs: 60,
          startedAt: '2026-12-02T00:00:02Z',
          completedAt: '2026-12-02T00:00:03Z',
          currentCasePath: null,
          currentIndex: null,
          suiteId: 'suite-2',
          suiteResultPath: '/tmp/suite-2/suite-result.json',
          summary: 'Batch replay success: 1/1 passed.',
          cases: [
            { casePath: 'fsq-tests/windows/auth/logout.fsq.yaml', caseName: 'Logout', caseId: 'logout', platform: 'windows', status: 'success', runId: 'r3', reportPath: '/tmp/r3/report.html', durationMs: 60, diagnosisSummary: null, errorMessage: null, warnings: [] },
          ],
          warnings: [],
        }, 202);
      }
      return jsonResponse({}, 404);
    }));

    render(<EntryApp />);
    fireEvent.click(await screen.findByRole('button', { name: 'Cases' }));

    const selectAllModule = await screen.findByLabelText('Select all cases in windows/auth');
    fireEvent.click(selectAllModule);

    const runSelectedBtn = screen.getByRole('button', { name: 'Replay Selected (2)' });
    fireEvent.click(runSelectedBtn);

    await screen.findByText(/Batch 2 \/ 2 · Passed 1 · Failed 1/);
    expect(screen.getByText('Logout button missing')).toBeInTheDocument();
    const reportLinks = screen.getAllByRole('link', { name: 'Open report' });
    expect(reportLinks).toHaveLength(2);
    expect(reportLinks[0]).toHaveAttribute('href', '#runs?platform=windows&run=r1');
    expect(reportLinks[1]).toHaveAttribute('href', '#runs?platform=windows&run=r2');
    expect(batchPayloads[0].casePaths).toEqual([
      'fsq-tests/windows/auth/login.fsq.yaml',
      'fsq-tests/windows/auth/logout.fsq.yaml',
    ]);

    const retryBtn = screen.getByRole('button', { name: 'Retry Failed (1)' });
    fireEvent.click(retryBtn);

    await screen.findByText(/Batch 1 \/ 1 · Passed 1 · Failed 0/);
    expect(batchPayloads[1].casePaths).toEqual(['fsq-tests/windows/auth/logout.fsq.yaml']);
  });
});
