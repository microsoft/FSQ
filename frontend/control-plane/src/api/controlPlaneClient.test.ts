import { controlPlaneClient, ControlPlaneApiError, validateRunSnapshot } from './controlPlaneClient';

afterEach(() => vi.restoreAllMocks());

it.each([
  ['history', () => controlPlaneClient.history()],
  ['report', () => controlPlaneClient.runReport('web', 'run-1')],
  ['report export', () => controlPlaneClient.exportReport('web', 'run-1', 'html')],
  ['bootstrap', () => controlPlaneClient.bootstrap()],
  ['cancel', () => controlPlaneClient.cancelRun('request-1')],
  ['snapshot', () => controlPlaneClient.runSnapshot('request-1')],
  ['ui snapshot', () => controlPlaneClient.uiSnapshot('request-1')],
  ['step artifacts', () => controlPlaneClient.stepArtifacts('request-1', 'step-1')],
  ['replay frames', () => controlPlaneClient.replayFrames('request-1')],
  ['replay video', () => controlPlaneClient.replayVideo('request-1')],
  ['replay upload', () => controlPlaneClient.uploadReplayVideo('request-1', 'video/webm', 'encoded')],
  ['config', () => controlPlaneClient.config()],
  ['saved GitHub models', () => controlPlaneClient.githubModels()],
  ['saved GitHub model update', () => controlPlaneClient.updateGithubModel('gpt-5')],
  ['Azure config save', () => controlPlaneClient.saveAzureConfig({ baseUrl: 'https://example.test', modelName: 'model', apiKey: 'key' })],
  ['GitHub device-flow start', () => controlPlaneClient.startGithubDeviceFlow()],
  ['GitHub device-flow status', () => controlPlaneClient.githubDeviceFlow('auth-1')],
  ['GitHub model retry', () => controlPlaneClient.retryGithubModels('auth-1')],
  ['GitHub model save', () => controlPlaneClient.saveGithubModel('auth-1', 'gpt-5')],
  ['GitHub device-flow cancellation', () => controlPlaneClient.cancelGithubDeviceFlow('auth-1')],
  ['connection test', () => controlPlaneClient.testConnection()],
])('rejects a malformed successful %s response', async (_name, request) => {
  vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({}), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  }));

  await expect(request()).rejects.toMatchObject({
    status: 200,
    body: expect.objectContaining({ code: 'invalid_response' }),
  });
});

it('validates GitHub config authMode and rejects removed sessionStatus or legacy fields', async () => {
    const fetch = vi.spyOn(globalThis, 'fetch')
      .mockResolvedValueOnce(new Response(JSON.stringify({
        configured: true,
        provider: { type: 'github_copilot', authMode: 'device_flow', modelName: 'gpt-5.2' },
      }), { status: 200, headers: { 'Content-Type': 'application/json' } }))
      .mockResolvedValueOnce(new Response(JSON.stringify({
        configured: true,
        provider: { type: 'github_copilot', authMode: 'gh_cli', modelName: 'gpt-5.4' },
      }), { status: 200, headers: { 'Content-Type': 'application/json' } }));

    await expect(controlPlaneClient.config()).resolves.toMatchObject({
      provider: { type: 'github_copilot', authMode: 'device_flow', modelName: 'gpt-5.2' },
    });
    await expect(controlPlaneClient.config()).resolves.toMatchObject({
      provider: { type: 'github_copilot', authMode: 'gh_cli', modelName: 'gpt-5.4' },
    });

    fetch.mockResolvedValueOnce(new Response(JSON.stringify({
      configured: true,
      provider: { type: 'github_copilot', authMode: 'device_flow', modelName: 'gpt-5.2', sessionStatus: 'configured' },
    }), { status: 200, headers: { 'Content-Type': 'application/json' } }));
    await expect(controlPlaneClient.config()).rejects.toMatchObject({ body: { code: 'invalid_response' } });

    fetch.mockResolvedValueOnce(new Response(JSON.stringify({
      configured: true,
      provider: { type: 'github_copilot', authMode: 'api_key', modelName: 'gpt-5.2' },
    }), { status: 200, headers: { 'Content-Type': 'application/json' } }));
    await expect(controlPlaneClient.config()).rejects.toMatchObject({ body: { code: 'invalid_response' } });
});

it('uses saved-session GitHub model endpoints and validates their secret-free shapes', async () => {
    const fetch = vi.spyOn(globalThis, 'fetch')
      .mockResolvedValueOnce(new Response(JSON.stringify({
        modelName: 'gpt-5',
        models: [{ id: 'gpt-5', name: 'GPT 5' }, { id: 'gpt-5.2', name: 'GPT 5.2' }],
      }), { status: 200, headers: { 'Content-Type': 'application/json' } }))
      .mockResolvedValueOnce(new Response(JSON.stringify({
        configured: true,
        provider: { type: 'github_copilot', authMode: 'device_flow', modelName: 'gpt-5.2' },
      }), { status: 200, headers: { 'Content-Type': 'application/json' } }));

    await expect(controlPlaneClient.githubModels()).resolves.toMatchObject({ modelName: 'gpt-5' });
    await expect(controlPlaneClient.updateGithubModel('gpt-5.2')).resolves.toMatchObject({
      provider: { modelName: 'gpt-5.2', authMode: 'device_flow' },
    });
    expect(fetch).toHaveBeenNthCalledWith(1, '/api/control-plane/config/github/models', expect.objectContaining({ method: 'POST', body: '{}' }));
    expect(fetch).toHaveBeenNthCalledWith(2, '/api/control-plane/config/github/model', expect.objectContaining({ method: 'PUT', body: '{"modelName":"gpt-5.2"}' }));
});

it.each([
  ['GitHub device-flow start', () => controlPlaneClient.startGithubDeviceFlow(), '/api/control-plane/config/github/device-flow', 'POST'],
  ['GitHub model retry', () => controlPlaneClient.retryGithubModels('auth-1'), '/api/control-plane/config/github/device-flow/auth-1/models', 'POST'],
  ['GitHub device-flow cancellation', () => controlPlaneClient.cancelGithubDeviceFlow('auth-1'), '/api/control-plane/config/github/device-flow/auth-1', 'DELETE'],
  ['connection test', () => controlPlaneClient.testConnection(), '/api/control-plane/config/test-connection', 'POST'],
])('sends no request fields for %s', async (_name, request, expectedUrl, expectedMethod) => {
  const fetch = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({
    savedPath: 'run-1.fsq.yaml',
    message: 'Saved YAML.',
  }), { status: 200, headers: { 'Content-Type': 'application/json' } }));

  await request().catch(() => undefined);

  expect(fetch).toHaveBeenCalledWith(
    expectedUrl,
    expect.objectContaining({ method: expectedMethod }),
  );
  expect(fetch.mock.calls[0][1]).not.toHaveProperty('body');
});

it('requires step artifacts to contain readable content or an item error', async () => {
  vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({
    available: true, stepId: 'step-1', message: null,
    artifacts: [{ kind: 'screenshot', phase: 'before', timestamp: null, mimeType: 'image/png' }],
  }), { status: 200, headers: { 'Content-Type': 'application/json' } }));
  await expect(controlPlaneClient.stepArtifacts('request-1', 'step-1')).rejects.toMatchObject({ body: expect.objectContaining({ code: 'invalid_response' }) });
});

it('loads and saves the strict OpenAI configuration and model-list contracts', async () => {
  const config = { configured: true, provider: { type: 'openai', authMode: 'api_key', modelName: 'gpt-5', apiKey: 'local-key' } };
  const fetch = vi.spyOn(globalThis, 'fetch')
    .mockResolvedValueOnce(new Response(JSON.stringify({ models: [{ id: 'gpt-5', name: 'gpt-5' }] })))
    .mockResolvedValueOnce(new Response(JSON.stringify(config)))
    .mockResolvedValueOnce(new Response(JSON.stringify({ success: true, provider: 'openai', modelName: 'gpt-5', durationMs: 15 })));
  await expect(controlPlaneClient.openaiModels('local-key')).resolves.toEqual({ models: [{ id: 'gpt-5', name: 'gpt-5' }] });
  await expect(controlPlaneClient.saveOpenAIConfig({ modelName: 'gpt-5', apiKey: 'local-key' })).resolves.toEqual(config);
  await expect(controlPlaneClient.testConnection()).resolves.toMatchObject({ provider: 'openai' });
  expect(fetch).toHaveBeenNthCalledWith(1, '/api/control-plane/config/openai/models', expect.objectContaining({ method: 'POST', body: JSON.stringify({ apiKey: 'local-key' }) }));
  expect(fetch).toHaveBeenNthCalledWith(2, '/api/control-plane/config/openai', expect.objectContaining({ method: 'PUT', body: JSON.stringify({ modelName: 'gpt-5', apiKey: 'local-key' }) }));
});

it.each([{ models: null }, { models: [{ id: 'gpt-5', name: '' }] }, { models: [{ id: 'gpt-5', name: 'gpt-5', apiKey: 'unexpected' }] }])('rejects invalid OpenAI model-list responses', async payload => {
  vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify(payload)));
  await expect(controlPlaneClient.openaiModels('local-key')).rejects.toMatchObject({ body: { code: 'invalid_response' } });
});

it('accepts empty OpenAI model discovery', async () => {
  vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ models: [] })));
  await expect(controlPlaneClient.openaiModels('local-key')).resolves.toEqual({ models: [] });
});

it('validates DeepSeek config, discovery, and connection results with exact fields', async () => {
  const config = { configured: true, provider: { type: 'deepseek', authMode: 'api_key', modelName: 'deepseek-flash', apiKey: 'local-key' } };
  const fetch = vi.spyOn(globalThis, 'fetch')
    .mockResolvedValueOnce(new Response(JSON.stringify({ models: [{ id: 'deepseek-flash', name: 'deepseek-flash' }] })))
    .mockResolvedValueOnce(new Response(JSON.stringify(config)))
    .mockResolvedValueOnce(new Response(JSON.stringify({ success: true, provider: 'deepseek', modelName: 'deepseek-flash', durationMs: 11 })));
  await expect(controlPlaneClient.deepseekModels('local-key')).resolves.toEqual({ models: [{ id: 'deepseek-flash', name: 'deepseek-flash' }] });
  await expect(controlPlaneClient.saveDeepSeekConfig({ apiKey: 'local-key', modelName: 'deepseek-flash' })).resolves.toEqual(config);
  await expect(controlPlaneClient.testConnection()).resolves.toMatchObject({ provider: 'deepseek' });
  expect(fetch).toHaveBeenNthCalledWith(1, '/api/control-plane/config/deepseek/models', expect.objectContaining({ method: 'POST', body: JSON.stringify({ apiKey: 'local-key' }) }));
  expect(fetch).toHaveBeenNthCalledWith(2, '/api/control-plane/config/deepseek', expect.objectContaining({ method: 'PUT', body: JSON.stringify({ apiKey: 'local-key', modelName: 'deepseek-flash' }) }));
});

it('rejects a DeepSeek configuration with an endpoint field', async () => {
  vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ configured: true, provider: { type: 'deepseek', authMode: 'api_key', modelName: 'deepseek-flash', apiKey: 'local-key', baseUrl: 'https://untrusted.example' } })));
  await expect(controlPlaneClient.config()).rejects.toMatchObject({ body: { code: 'invalid_response' } });
});

it('validates Gemini config and discovery with exact fields', async () => {
  const config = { configured: true, provider: { type: 'google_gemini', authMode: 'api_key', modelName: 'gemini-3.8-flash', apiKey: 'local-key' } };
  vi.spyOn(globalThis, 'fetch')
    .mockResolvedValueOnce(new Response(JSON.stringify({ models: [{ id: 'gemini-3.8-flash', name: 'Flash' }] })))
    .mockResolvedValueOnce(new Response(JSON.stringify(config)))
    .mockResolvedValueOnce(new Response(JSON.stringify({ success: true, provider: 'google_gemini', modelName: 'gemini-3.8-flash', durationMs: 12, apiKey: 'must-not-leak' })));
  await expect(controlPlaneClient.googleGeminiModels('local-key')).resolves.toEqual({ models: [{ id: 'gemini-3.8-flash', name: 'Flash' }] });
  await expect(controlPlaneClient.saveGoogleGeminiConfig({ apiKey: 'local-key', modelName: 'gemini-3.8-flash' })).resolves.toEqual(config);
  await expect(controlPlaneClient.testConnection()).rejects.toMatchObject({ body: { code: 'invalid_response' } });
});

it('loads, saves, and tests Kimi with exact region-aware transports', async () => {
  const signal = new AbortController().signal;
  const config = { configured: true, provider: { type: 'kimi', authMode: 'api_key', region: 'global', modelName: 'kimi-k3', apiKey: 'global-key' } };
  const fetch = vi.spyOn(globalThis, 'fetch')
    .mockResolvedValueOnce(new Response(JSON.stringify({ models: [{ id: 'kimi-k3', name: 'kimi-k3' }] })))
    .mockResolvedValueOnce(new Response(JSON.stringify(config)))
    .mockResolvedValueOnce(new Response(JSON.stringify({ success: true, provider: 'kimi', modelName: 'kimi-k3', durationMs: 14 })));

  await expect(controlPlaneClient.kimiModels({ region: 'global', apiKey: 'global-key' }, signal)).resolves.toEqual({ models: [{ id: 'kimi-k3', name: 'kimi-k3' }] });
  await expect(controlPlaneClient.saveKimiConfig({ region: 'global', modelName: 'kimi-k3', apiKey: 'global-key' }, signal)).resolves.toEqual(config);
  await expect(controlPlaneClient.testConnection(signal)).resolves.toMatchObject({ provider: 'kimi' });

  expect(fetch).toHaveBeenNthCalledWith(1, '/api/control-plane/config/kimi/models', expect.objectContaining({
    method: 'POST', body: JSON.stringify({ region: 'global', apiKey: 'global-key' }), signal,
  }));
  expect(fetch).toHaveBeenNthCalledWith(2, '/api/control-plane/config/kimi', expect.objectContaining({
    method: 'PUT', body: JSON.stringify({ region: 'global', modelName: 'kimi-k3', apiKey: 'global-key' }), signal,
  }));
});

it.each([
  { type: 'kimi', authMode: 'api_key', modelName: 'kimi-k3', apiKey: 'key' },
  { type: 'kimi', authMode: 'api_key', region: '', modelName: 'kimi-k3', apiKey: 'key' },
  { type: 'kimi', authMode: 'api_key', region: 'us', modelName: 'kimi-k3', apiKey: 'key' },
  { type: 'kimi', authMode: 'api_key', region: 'cn', modelName: '', apiKey: 'key' },
  { type: 'kimi', authMode: 'api_key', region: 'cn', modelName: 'kimi-k3', apiKey: ' ' },
  { type: 'kimi', authMode: 'api_key', region: 'cn', modelName: 'kimi-k3', apiKey: 'key', endpoint: 'https://example.test' },
])('rejects malformed Kimi Config projections', async provider => {
  vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ configured: true, provider })));
  await expect(controlPlaneClient.config()).rejects.toMatchObject({ body: { code: 'invalid_response' } });
});

it('rejects an OpenAI configuration with a custom endpoint', async () => {
  vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ configured: true, provider: { type: 'openai', authMode: 'api_key', modelName: 'gpt-5', apiKey: 'local-key', baseUrl: 'https://untrusted.example' } })));
  await expect(controlPlaneClient.config()).rejects.toMatchObject({ body: { code: 'invalid_response' } });
});

it('accepts Config responses without admitting GitHub token fields into the contract', async () => {
  vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({
    configured: true,
    provider: { type: 'github_copilot', authMode: 'device_flow', modelName: 'gpt-5.5' },
  }), { status: 200, headers: { 'Content-Type': 'application/json' } }));

  await expect(controlPlaneClient.config()).resolves.toEqual({
    configured: true,
    provider: { type: 'github_copilot', authMode: 'device_flow', modelName: 'gpt-5.5' },
  });
});

it('rejects a GitHub Config projection containing an unexpected token field', async () => {
  vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({
    configured: true,
    provider: { type: 'github_copilot', authMode: 'device_flow', modelName: 'gpt-5.5', accessToken: 'must-not-enter-state' },
  }), { status: 200, headers: { 'Content-Type': 'application/json' } }));

  await expect(controlPlaneClient.config()).rejects.toMatchObject({
    body: expect.objectContaining({ code: 'invalid_response' }),
  });
});

it('rejects malformed stream snapshots and non-image screen responses', async () => {
  expect(() => validateRunSnapshot({ requestId: 'request-1' }, 'run stream')).toThrowError(ControlPlaneApiError);
  vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response('not an image', {
    status: 200,
    headers: { 'Content-Type': 'text/plain' },
  }));

  await expect(controlPlaneClient.screen('request-1', 1)).rejects.toMatchObject({
    body: expect.objectContaining({ code: 'invalid_response' }),
  });
});

it('rejects rendered history fields with invalid types', async () => {
  vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ platforms: ['web'], filters: {}, matched_count: 1, returned_count: 1, truncated: false, warnings: [], runs: [{ run_id: 'r1', platform: 'web', status: 'success', started_at: { unsafe: 'object' }, warnings: [] }] })));
  await expect(controlPlaneClient.history()).rejects.toMatchObject({ body: { code: 'invalid_response' } });
});

it('rejects another Run or format in a successful export response', async () => {
  vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ run_id: 'other', platform: 'android', export_id: 'e1', format: 'json', files: [{ file_id: 'report', name: 'report.json', mime_type: 'application/json', size_bytes: 3, download_url: '/api/control-plane/history/android/other/exports/e1/files/report' }], warnings: [] })));
  await expect(controlPlaneClient.exportReport('web', 'r1', 'html')).rejects.toMatchObject({ body: { code: 'invalid_response' } });
});

it('accepts unknown historical status and completed tool transport facts', async () => {
  vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(new Response(JSON.stringify({ platforms: ['web'], filters: {}, matched_count: 1, returned_count: 1, truncated: false, warnings: [], runs: [{ run_id: 'history', platform: 'web', status: null, started_at: null, mode: null, warnings: [] }] })));
  expect((await controlPlaneClient.history()).runs[0].status).toBeNull();
  const report = { schema_version: 'fsq.report/v1', run: { run_id: 'r1', platform: 'web', gate: { status: 'incomplete', reasons: [] } }, source: {}, execution: { outcome: 'inconclusive' }, verification: { status: 'unknown' }, evidence: { status: 'unavailable' }, processing: {}, steps: [], artifacts: [], metrics: {}, lineage: {}, comparison: {}, warnings: [], logs: [], tool_calls: [{ status: 'completed', tool_name: 'read_file', tool_origin: 'agent_tool' }] };
  vi.mocked(fetch).mockResolvedValueOnce(new Response(JSON.stringify({ run_id: 'r1', platform: 'web', report, warnings: [] })));
  expect((await controlPlaneClient.runReport('web', 'r1')).report.tool_calls[0].status).toBe('completed');
});

it('accepts backend recording warning with nullable live timestamp', () => {
  const value={requestId:'r',runId:'run',platform:'web',targetId:'chrome',mode:'explore',status:'failed',source:{goal:'g'},startedAt:'2026-09-08T00:00:00Z',completedAt:null,cancelRequested:false,events:[{sequence:1,time:null,phase:'finalizing',label:'Dynamic recording',status:'failed',message:'Recording unavailable'}],activeStep:null,result:null,summary:'failed',screenshotRevision:0,uiSnapshotRevision:0,evidenceAvailable:false,reportAvailable:false,terminal:true};
  expect(validateRunSnapshot({ ...value, workflow: 'quick-test', application: null }).events[0].time).toBeNull();
});
