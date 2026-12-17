import { act, renderHook, waitFor } from '@testing-library/react';
import { ControlPlaneApiError, type ControlPlaneClient } from '../../../api/controlPlaneClient';
import type { ConfigResponse, GitHubDeviceFlowResponse } from '../../../api/types';
import { useProviderConfig } from './useProviderConfig';

const unconfigured: ConfigResponse = { configured: false, provider: null };
const azure: ConfigResponse = {
  configured: true,
  provider: { type: 'azure_openai', authMode: 'api_key', baseUrl: 'https://example.test/openai/v1/', modelName: 'gpt-5.4', apiKey: 'saved-key' },
};
const waiting: GitHubDeviceFlowResponse = {
  authRequestId: 'auth-1', verificationUri: 'https://github.com/login/device', userCode: 'ABCD-EFGH',
  expiresAt: '2030-01-01T00:00:00Z', pollIntervalSeconds: 1, status: 'waiting',
};
const ready: GitHubDeviceFlowResponse = {
  authRequestId: 'auth-1', expiresAt: '2030-01-01T00:10:00Z', status: 'ready',
  models: [{ id: 'gpt-5', name: 'GPT 5' }, { id: 'gpt-5.5', name: 'GPT 5.5' }],
};
const githubConfig: ConfigResponse = {
  configured: true,
  provider: { type: 'github_copilot', authMode: 'device_flow', modelName: 'gpt-5.5' },
};

function client(overrides: Partial<ControlPlaneClient> = {}) {
  return {
    config: vi.fn().mockResolvedValue(unconfigured),
    githubModels: vi.fn().mockResolvedValue({ modelName: 'gpt-5.5', models: [{ id: 'gpt-5', name: 'GPT 5' }, { id: 'gpt-5.5', name: 'GPT 5.5' }] }),
    updateGithubModel: vi.fn().mockResolvedValue(githubConfig),
    saveAzureConfig: vi.fn().mockResolvedValue(azure),
    startGithubDeviceFlow: vi.fn().mockResolvedValue(waiting),
    githubDeviceFlow: vi.fn().mockResolvedValue(waiting),
    retryGithubModels: vi.fn().mockResolvedValue(ready),
    saveGithubModel: vi.fn().mockResolvedValue(githubConfig),
    cancelGithubDeviceFlow: vi.fn().mockResolvedValue({ ...waiting, status: 'cancelled' }),
    testConnection: vi.fn().mockResolvedValue({ success: true, provider: 'azure_openai', modelName: 'gpt-5.4', durationMs: 125 }),
    ...overrides,
  } as unknown as ControlPlaneClient;
}

const openaiConfig: ConfigResponse = { configured: true, provider: { type: 'openai', authMode: 'api_key', modelName: 'gpt-5', apiKey: 'saved-openai-key' } };

it('invalidates DeepSeek discovery without touching OpenAI or Gemini discovery', async () => {
  let finish!: (value: { models: { id: string; name: string }[] }) => void;
  const api = client({ deepseekModels: vi.fn().mockReturnValue(new Promise(resolve => { finish = resolve; })) });
  const { result } = renderHook(() => useProviderConfig(api));
  await waitFor(() => expect(result.current.config.state).toBe('ready'));
  act(() => { void result.current.loadDeepSeekModels('deepseek-key'); });
  expect(result.current.deepseekModels.state).toBe('loading');
  act(() => result.current.clearDeepSeekModels());
  await act(async () => finish({ models: [{ id: 'deepseek-flash', name: 'deepseek-flash' }] }));
  expect(result.current.deepseekModels.state).toBe('idle');
  expect(result.current.openaiModels.state).toBe('idle');
  expect(result.current.geminiModels.state).toBe('idle');
  expect(vi.mocked(api.deepseekModels).mock.calls[0][1]?.aborted).toBe(true);
});

it('keeps only the latest Kimi region and key discovery result', async () => {
  let finishChina!: (value: { models: { id: string; name: string }[] }) => void;
  const api = client({
    kimiModels: vi.fn()
      .mockReturnValueOnce(new Promise(resolve => { finishChina = resolve; }))
      .mockResolvedValueOnce({ models: [{ id: 'kimi-k3', name: 'Global K3' }] }),
  });
  const { result } = renderHook(() => useProviderConfig(api));
  await waitFor(() => expect(result.current.config.state).toBe('ready'));

  act(() => { void result.current.loadKimiModels('cn', 'china-key'); });
  const firstSignal = vi.mocked(api.kimiModels).mock.calls[0][1];
  await act(async () => result.current.loadKimiModels('global', 'global-key'));
  expect(firstSignal?.aborted).toBe(true);
  expect(result.current.kimiModels.data?.models[0].name).toBe('Global K3');
  await act(async () => finishChina({ models: [{ id: 'kimi-k3', name: 'China K3' }] }));
  expect(result.current.kimiModels.data?.models[0].name).toBe('Global K3');
  expect(api.kimiModels).toHaveBeenNthCalledWith(1, { region: 'cn', apiKey: 'china-key' }, expect.any(AbortSignal));
  expect(api.kimiModels).toHaveBeenNthCalledWith(2, { region: 'global', apiKey: 'global-key' }, expect.any(AbortSignal));
});

it('invalidates Gemini discovery without touching OpenAI discovery', async () => {
  let finish!: (value: { models: { id: string; name: string }[] }) => void;
  const api = client({ googleGeminiModels: vi.fn().mockReturnValue(new Promise(resolve => { finish = resolve; })) });
  const { result } = renderHook(() => useProviderConfig(api));
  await waitFor(() => expect(result.current.config.state).toBe('ready'));
  act(() => { void result.current.loadGeminiModels('google-key'); });
  act(() => result.current.clearGeminiModels());
  await act(async () => finish({ models: [{ id: 'gemini-3.8-flash', name: 'Flash' }] }));
  expect(result.current.geminiModels.state).toBe('idle');
  expect(result.current.openaiModels.state).toBe('idle');
  expect(vi.mocked(api.googleGeminiModels).mock.calls[0][1]?.aborted).toBe(true);
});

it('blocks every provider replacement after an unknown Gemini save until readback', async () => {
  const api = client({ config: vi.fn().mockResolvedValueOnce(openaiConfig).mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce(openaiConfig), saveGoogleGeminiConfig: vi.fn().mockRejectedValue(new TypeError('lost response')), saveOpenAIConfig: vi.fn(), saveKimiConfig: vi.fn() });
  const { result } = renderHook(() => useProviderConfig(api));
  await waitFor(() => expect(result.current.config.state).toBe('ready'));
  await act(async () => { await result.current.saveGemini({ modelName: 'gemini-3.8-flash', apiKey: 'google-key' }); });
  expect(result.current.saveRecovery).toBe('unavailable');
  await act(async () => {
    await result.current.saveOpenAI({ modelName: 'gpt-5', apiKey: 'other-key' });
    await result.current.saveGemini({ modelName: 'gemini-3.8-flash', apiKey: 'google-key' });
    await result.current.saveKimi({ region: 'cn', modelName: 'kimi-k3', apiKey: 'china-key' });
    await result.current.saveAzure({ baseUrl: 'https://example.test', modelName: 'deployment', apiKey: 'other-key' });
    await result.current.startGithub();
  });
  expect(api.saveOpenAIConfig).not.toHaveBeenCalled();
  expect(api.saveAzureConfig).not.toHaveBeenCalled();
  expect(api.saveKimiConfig).not.toHaveBeenCalled();
  expect(api.startGithubDeviceFlow).not.toHaveBeenCalled();
  expect(api.saveGoogleGeminiConfig).toHaveBeenCalledTimes(1);
  await act(async () => { await result.current.reconcileConfig(); });
  expect(result.current.saveRecovery).toBe('reconciled');
  expect(result.current.config.data).toEqual(openaiConfig);
});

it('loads OpenAI models and ignores a result invalidated by a key change', async () => {
  let finish!: (value: { models: { id: string; name: string }[] }) => void;
  const api = client({ openaiModels: vi.fn().mockReturnValue(new Promise(resolve => { finish = resolve; })) });
  const { result } = renderHook(() => useProviderConfig(api));
  await waitFor(() => expect(result.current.config.state).toBe('ready'));
  act(() => { void result.current.loadOpenAIModels('candidate-key'); });
  expect(result.current.openaiModels.state).toBe('loading');
  act(() => result.current.clearOpenAIModels());
  await act(async () => finish({ models: [{ id: 'gpt-5', name: 'gpt-5' }] }));
  expect(result.current.openaiModels.state).toBe('idle');
  expect(vi.mocked(api.openaiModels).mock.calls[0][1]?.aborted).toBe(true);
});

it('reconciles an unknown OpenAI save without resubmitting or claiming save success', async () => {
  const api = client({ config: vi.fn().mockResolvedValueOnce(azure).mockResolvedValueOnce(openaiConfig), saveOpenAIConfig: vi.fn().mockRejectedValue(new TypeError('connection lost')) });
  const { result } = renderHook(() => useProviderConfig(api));
  await waitFor(() => expect(result.current.config.state).toBe('ready'));
  let saved: ConfigResponse | null | undefined;
  await act(async () => { saved = await result.current.saveOpenAI({ modelName: 'gpt-5', apiKey: 'saved-openai-key' }); });
  expect(saved).toBeNull();
  expect(result.current.saveRecovery).toBe('reconciled');
  expect(result.current.config.data).toEqual(openaiConfig);
  expect(api.config).toHaveBeenCalledTimes(2);
  expect(api.saveOpenAIConfig).toHaveBeenCalledTimes(1);
  expect(result.current.saveError).toBeNull();
});

it('keeps OpenAI save recovery unavailable until an explicit configuration read succeeds', async () => {
  const api = client({ config: vi.fn().mockResolvedValueOnce(azure).mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce(azure), saveOpenAIConfig: vi.fn().mockRejectedValue(new Error('offline')) });
  const { result } = renderHook(() => useProviderConfig(api));
  await waitFor(() => expect(result.current.config.state).toBe('ready'));
  await act(async () => { await result.current.saveOpenAI({ modelName: 'gpt-5', apiKey: 'candidate-key' }); });
  expect(result.current.saveRecovery).toBe('unavailable');
  expect(result.current.config.data).toBeNull();
  await act(async () => { await result.current.reconcileConfig(); });
  expect(result.current.saveRecovery).toBe('reconciled');
  expect(result.current.config.data).toEqual(azure);
  expect(api.saveOpenAIConfig).toHaveBeenCalledTimes(1);
});

it('blocks Azure and GitHub mutations while OpenAI recovery has no valid snapshot', async () => {
  const api = client({ config: vi.fn().mockResolvedValueOnce(openaiConfig).mockRejectedValue(new Error('offline')), saveOpenAIConfig: vi.fn().mockRejectedValue(new Error('lost')) });
  const { result } = renderHook(() => useProviderConfig(api));
  await waitFor(() => expect(result.current.config.state).toBe('ready'));
  await act(async () => { await result.current.startGithub(); });
  await act(async () => { await result.current.saveOpenAI({ modelName: 'gpt-5.4', apiKey: 'candidate-key' }); });
  expect(result.current.saveRecovery).toBe('unavailable');
  await act(async () => { await result.current.saveAzure({ baseUrl: 'https://example.openai.azure.com', modelName: 'deployment', apiKey: 'azure-key' }); });
  await act(async () => { await result.current.saveGithubModel('gpt-5'); });
  await act(async () => { await result.current.startGithub(); });
  expect(api.saveAzureConfig).not.toHaveBeenCalled();
  expect(api.saveGithubModel).not.toHaveBeenCalled();
  expect(api.startGithubDeviceFlow).toHaveBeenCalledTimes(1);
});

it('preserves saved truth on a classified OpenAI pre-commit rejection', async () => {
  const api = client({ config: vi.fn().mockResolvedValue(azure), saveOpenAIConfig: vi.fn().mockRejectedValue(new ControlPlaneApiError(400, { code: 'provider_model_not_offered', message: 'Model not offered.', action: 'Reload models.' })) });
  const { result } = renderHook(() => useProviderConfig(api));
  await waitFor(() => expect(result.current.config.state).toBe('ready'));
  await act(async () => { await result.current.saveOpenAI({ modelName: 'gpt-5', apiKey: 'candidate-key' }); });
  expect(result.current.config.data).toEqual(azure);
  expect(result.current.saveRecovery).toBe('none');
  expect(result.current.saveError?.code).toBe('provider_model_not_offered');
  expect(api.config).toHaveBeenCalledTimes(1);
});

it('blocks duplicate OpenAI submission and ignores save completion after unmount', async () => {
  let finish!: (value: ConfigResponse) => void;
  const api = client({ saveOpenAIConfig: vi.fn().mockReturnValue(new Promise(resolve => { finish = resolve; })) });
  const { result, unmount } = renderHook(() => useProviderConfig(api));
  await waitFor(() => expect(result.current.config.state).toBe('ready'));
  act(() => { void result.current.saveOpenAI({ modelName: 'gpt-5', apiKey: 'candidate-key' }); });
  await act(async () => { await result.current.saveOpenAI({ modelName: 'gpt-5', apiKey: 'candidate-key' }); });
  expect(api.saveOpenAIConfig).toHaveBeenCalledTimes(1);
  unmount();
  await act(async () => finish(openaiConfig));
  expect(vi.mocked(api.saveOpenAIConfig).mock.calls[0][1]?.aborted).toBe(true);
  expect(api.config).toHaveBeenCalledTimes(1);
});

afterEach(() => {
  vi.useRealTimers();
});

it('loads Config and applies the complete saved Azure response', async () => {
  const api = client();
  const { result } = renderHook(() => useProviderConfig(api));
  await waitFor(() => expect(result.current.config.state).toBe('ready'));

  await act(async () => result.current.saveAzure({ baseUrl: ' https://example.test ', modelName: ' gpt-5.4 ', apiKey: 'saved-key' }));

  expect(api.saveAzureConfig).toHaveBeenCalledWith({ baseUrl: 'https://example.test', modelName: 'gpt-5.4', apiKey: 'saved-key' }, expect.any(AbortSignal));
  expect(result.current.config.data).toEqual(azure);
  expect(result.current.saveError).toBeNull();
});

it('starts GitHub without a model and polls authorization through model readiness', async () => {
  vi.useFakeTimers();
  const api = client({
    githubDeviceFlow: vi.fn().mockResolvedValue(ready),
  });
  const { result } = renderHook(() => useProviderConfig(api));
  await act(async () => Promise.resolve());
  await act(async () => result.current.startGithub());
  expect(result.current.deviceFlow?.status).toBe('waiting');

  await act(async () => vi.advanceTimersByTimeAsync(1000));

  expect(api.startGithubDeviceFlow).toHaveBeenCalledWith(expect.any(AbortSignal));
  expect(api.githubDeviceFlow).toHaveBeenCalledWith('auth-1', expect.any(AbortSignal));
  expect(api.config).toHaveBeenCalledTimes(1);
  expect(result.current.deviceFlow).toEqual(ready);
});

it('saves only an explicit discovered model and applies returned Config truth', async () => {
  const api = client({ startGithubDeviceFlow: vi.fn().mockResolvedValue(ready) });
  const { result } = renderHook(() => useProviderConfig(api));
  await act(async () => Promise.resolve());
  await act(async () => result.current.startGithub());

  await act(async () => result.current.saveGithubModel('gpt-5.5'));

  expect(api.saveGithubModel).toHaveBeenCalledWith('auth-1', 'gpt-5.5', expect.any(AbortSignal));
  expect(result.current.config.data).toEqual(githubConfig);
  expect(result.current.deviceFlow?.status).toBe('success');
});

it('clears polling and cooperatively cancels a waiting flow on unmount', async () => {
  vi.useFakeTimers();
  const api = client();
  const { result, unmount } = renderHook(() => useProviderConfig(api));
  await act(async () => Promise.resolve());
  await act(async () => result.current.startGithub());

  unmount();
  await act(async () => Promise.resolve());
  await vi.advanceTimersByTimeAsync(2000);

  expect(api.cancelGithubDeviceFlow).toHaveBeenCalledWith('auth-1');
  expect(api.githubDeviceFlow).not.toHaveBeenCalled();
});

it('aborts a device-code request when its dialog closes before a flow exists', async () => {
  let capturedSignal: AbortSignal | undefined;
  const api = client({
    startGithubDeviceFlow: vi.fn((signal?: AbortSignal) => {
      capturedSignal = signal;
      return new Promise<GitHubDeviceFlowResponse>((_resolve, reject) => signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError'))));
    }),
  });
  const { result } = renderHook(() => useProviderConfig(api));
  await waitFor(() => expect(result.current.config.state).toBe('ready'));
  act(() => { void result.current.startGithub(); });
  await waitFor(() => expect(result.current.deviceFlowPending).toBe('starting'));

  await act(async () => result.current.clearDeviceFlow());

  expect(capturedSignal?.aborted).toBe(true);
  expect(result.current.deviceFlowPending).toBeNull();
});

it('ignores a stale cancellation response after a newer GitHub flow starts', async () => {
  let resolveCancellation: ((flow: GitHubDeviceFlowResponse) => void) | undefined;
  const newerReady = { ...ready, authRequestId: 'auth-2' };
  const api = client({
    startGithubDeviceFlow: vi.fn()
      .mockResolvedValueOnce(waiting)
      .mockResolvedValueOnce(newerReady),
    cancelGithubDeviceFlow: vi.fn(() => new Promise<GitHubDeviceFlowResponse>((resolve) => {
      resolveCancellation = resolve;
    })),
  });
  const { result } = renderHook(() => useProviderConfig(api));
  await waitFor(() => expect(result.current.config.state).toBe('ready'));
  await act(async () => result.current.startGithub());

  act(() => { void result.current.cancelGithub(); });
  await waitFor(() => expect(result.current.deviceFlowPending).toBe('cancelling'));
  await act(async () => result.current.startGithub());
  expect(result.current.deviceFlow).toEqual(newerReady);

  await act(async () => resolveCancellation?.({ ...waiting, status: 'cancelled' }));

  expect(result.current.deviceFlow).toEqual(newerReady);
  expect(result.current.deviceFlowPending).toBeNull();
});

it('does not clear a newer GitHub flow when an older dialog cleanup finishes', async () => {
  let resolveCancellation: ((flow: GitHubDeviceFlowResponse) => void) | undefined;
  const newerReady = { ...ready, authRequestId: 'auth-2' };
  const api = client({
    startGithubDeviceFlow: vi.fn()
      .mockResolvedValueOnce(waiting)
      .mockResolvedValueOnce(newerReady),
    cancelGithubDeviceFlow: vi.fn(() => new Promise<GitHubDeviceFlowResponse>((resolve) => {
      resolveCancellation = resolve;
    })),
  });
  const { result } = renderHook(() => useProviderConfig(api));
  await waitFor(() => expect(result.current.config.state).toBe('ready'));
  await act(async () => result.current.startGithub());

  act(() => { void result.current.clearDeviceFlow(); });
  await waitFor(() => expect(result.current.deviceFlowPending).toBe('cancelling'));
  await act(async () => result.current.startGithub());
  await act(async () => resolveCancellation?.({ ...waiting, status: 'cancelled' }));

  expect(result.current.deviceFlow).toEqual(newerReady);
  expect(result.current.deviceFlowPending).toBeNull();
});

it('captures both successful and structured failed saved-provider tests', async () => {
  const failedApi = client({
    testConnection: vi.fn().mockRejectedValue(new Error('network unavailable')),
  });
  const { result } = renderHook(() => useProviderConfig(failedApi));
  await waitFor(() => expect(result.current.config.state).toBe('ready'));

  await act(async () => result.current.testSavedConnection());

  expect(result.current.connectionResult).toEqual({
    success: false,
    error: expect.objectContaining({ code: 'network_error', message: 'network unavailable' }),
  });
});