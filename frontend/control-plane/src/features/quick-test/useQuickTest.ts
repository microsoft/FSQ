import { useCallback, useEffect, useRef, useState } from 'react';
import { ControlPlaneApiError, controlPlaneClient, toApiError } from '../../api/controlPlaneClient';
import type {
  ApiErrorBody,
  BootstrapResponse,
  QuickTestContext,
  QuickTestPlatformId,
  QuickTestReplayPayload,
} from '../../api/types';
import { useRunStream } from '../workbench/hooks/useRunStream';

export type WindowsTargetPreset =
  | 'auto'
  | 'edge'
  | 'edge-beta'
  | 'edge-dev'
  | 'edge-canary'
  | 'notepad'
  | 'calculator'
  | 'custom';

export const WINDOWS_TARGET_PRESETS: readonly { id: WindowsTargetPreset; label: string }[] = [
  { id: 'auto', label: 'Auto from goal' },
  { id: 'edge', label: 'Edge' },
  { id: 'edge-beta', label: 'Edge Beta' },
  { id: 'edge-dev', label: 'Edge Dev' },
  { id: 'edge-canary', label: 'Edge Canary' },
  { id: 'notepad', label: 'Notepad' },
  { id: 'calculator', label: 'Calculator' },
  { id: 'custom', label: 'Custom executable path' },
];

function needsTarget(platform: QuickTestPlatformId | ''): platform is 'android' | 'ios' | 'web' {
  return platform === 'android' || platform === 'ios' || platform === 'web';
}

function isWindowsHostConfigurationReady(data: QuickTestContext | null): boolean {
  return Boolean(
    data
    && data.platform === 'windows'
    && data.diagnostics
    && data.diagnostics.checks.configuration.status !== 'error'
    && data.diagnostics.checks.configuration.status !== 'unavailable',
  );
}

export interface QuickTestComparison {
  exploreDurationMs: number;
  replayDurationMs: number;
  casePath: string | null;
}

/** Preparation owns context, submission, replay, and local transient form state. Execution remains in the shared run stream. */
export function useQuickTest(active: boolean) {
  const [bootstrap, setBootstrap] = useState<BootstrapResponse | null>(null);
  const [bootstrapError, setBootstrapError] = useState<ApiErrorBody | null>(null);
  const [platform, setPlatform] = useState<QuickTestPlatformId | ''>('');
  const [targetId, setTargetId] = useState('');
  const [windowsPreset, setWindowsPreset] = useState<WindowsTargetPreset>('auto');
  const [customExePath, setCustomExePath] = useState<string>('');
  const [windowsSandbox, setWindowsSandbox] = useState<boolean>(false);
  const selectionCleared = useRef(false);
  const contextGeneration = useRef(0);
  const contextController = useRef<AbortController | null>(null);
  const [goal, setGoal] = useState('');
  const [context, setContext] = useState<QuickTestContext | null>(null);
  const [contextLoading, setContextLoading] = useState(false);
  const [windowsHostReadyCache, setWindowsHostReadyCache] = useState(false);
  const [choices, setChoices] = useState<QuickTestContext['choices']>([]);
  const [contextError, setContextError] = useState<ApiErrorBody | null>(null);
  const [revision, setRevision] = useState(0);
  const [requestId, setRequestId] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const [uncertain, setUncertain] = useState(false);
  const [error, setError] = useState<ApiErrorBody | null>(null);
  const [lastSavedCasePath, setLastSavedCasePath] = useState<string | null>(null);
  const startLock = useRef(false);
  const requestRef = useRef(requestId);
  requestRef.current = requestId;
  const [restoredRequest, setRestoredRequest] = useState<string | null>(null);
  const submitted = useRef<{ requestId: string; goal: string } | null>(null);
  const bootstrapGeneration = useRef(0);
  const { snapshot: streamed, connection, error: streamError } = useRunStream(requestId);
  const snapshot = streamed?.requestId === requestId && streamed.workflow === 'quick-test' ? streamed : null;
  const identityError: ApiErrorBody | null = streamed && requestId && !snapshot ? {
    code: 'task_mismatch', message: 'The server snapshot does not match this Quick Test task.',
    action: 'Check the server task before starting another test.',
  } : null;
  const preparationFailed = snapshot?.terminal === true && snapshot.runId === null;
  const running = Boolean(requestId) && !preparationFailed;
  const locked = starting || uncertain || running;
  const platforms = bootstrap?.quickTestPlatforms ?? bootstrap?.platforms;
  const targetNeeded = needsTarget(platform);
  const hasDeviceSelection = platform === 'android' || platform === 'ios';

  const effectiveWindowsApp = platform === 'windows'
    ? windowsPreset === 'auto'
      ? undefined
      : windowsPreset === 'custom'
        ? customExePath.trim() || undefined
        : windowsPreset
    : undefined;

  const hostWindowsReady = platform === 'windows' && (
    context?.platform === 'windows'
      ? isWindowsHostConfigurationReady(context)
      : windowsHostReadyCache
  );

  const effectiveSandbox: 'wsb' | undefined = platform === 'windows' && windowsSandbox && hostWindowsReady ? 'wsb' : undefined;

  const reconcile = useCallback(async (explicit = false) => {
    const generation = ++bootstrapGeneration.current;
    try {
      const data = await controlPlaneClient.bootstrap();
      if (generation !== bootstrapGeneration.current) return;
      setBootstrap(data);
      setBootstrapError(null);
      const task = data.activeTask;
      if (task && task.requestId !== requestRef.current) {
        if (task.mode === 'strict') {
          try {
            // Batches reserve the same global slot but recover in Cases, not the single-Run stream.
            await controlPlaneClient.getQuickTestReplayBatch(task.requestId);
            return;
          } catch (caught) {
            if (!(caught instanceof ControlPlaneApiError) || caught.body.code !== 'batch_not_found') throw caught;
          }
        }
        if (generation !== bootstrapGeneration.current || task.requestId === requestRef.current) return;
        if (needsTarget(task.platform)) contextController.current?.abort();
        ++contextGeneration.current;
        if (task.platform !== 'windows') setWindowsHostReadyCache(false);
        setRestoredRequest(task.requestId);
        setRequestId(task.requestId);
        setPlatform(task.platform);
        setTargetId(needsTarget(task.platform) ? task.targetId ?? '' : '');
        setUncertain(false);
      } else if (explicit && !data.busy) {
        setUncertain(false);
      }
    } catch (caught) {
      if (generation === bootstrapGeneration.current) setBootstrapError(toApiError(caught));
    }
  }, []);

  useEffect(() => {
    if (active) void reconcile();
    return () => { ++bootstrapGeneration.current; };
  }, [active, reconcile]);

  if (snapshot && restoredRequest === snapshot.requestId) {
    if (snapshot.source.goal !== undefined) setGoal(snapshot.source.goal);
    if (snapshot.source.goal !== undefined || snapshot.terminal) setRestoredRequest(null);
  }

  useEffect(() => {
    if (platform !== 'windows') setWindowsHostReadyCache(false);
    if (!platform || locked || !active) {
      setContextLoading(false);
      return;
    }
    const controller = new AbortController();
    contextController.current = controller;
    const generation = ++contextGeneration.current;
    const applies = () => !controller.signal.aborted && (!targetNeeded || (generation === contextGeneration.current && !startLock.current));
    setContext(null);
    setContextError(null);
    setContextLoading(true);
    const contextPromise = platform === 'windows' && windowsSandbox
      ? controlPlaneClient.quickTestContext(platform, targetId || undefined, controller.signal, 'wsb')
      : controlPlaneClient.quickTestContext(platform, targetId || undefined, controller.signal);
    void contextPromise.then(data => {
      if (!applies()) return;
      const expectedTarget = targetNeeded ? targetId || null : null;
      if (data.platform !== platform || data.targetId !== expectedTarget) {
        setContextLoading(false);
        setContextError({ code: 'context_mismatch', message: 'Environment checks do not match the selected platform or target.', action: 'Recheck environment.' });
        return;
      }
      if (targetNeeded && data.choices.some(choice => !choice.id.trim())) {
        setContextLoading(false);
        setContextError({ code: 'invalid_response', message: 'The Control Plane server returned an invalid response.', action: 'Recheck environment.' });
        return;
      }
      setChoices(data.choices);
      const targetDiscoveryBlocked = data.platform === 'android' && data.diagnostics?.checks.configuration.status === 'error';
      if (targetNeeded) {
        const eligible = data.choices.filter(choice => choice.selectable && choice.status === 'ready');
        if (!targetId && !selectionCleared.current && !targetDiscoveryBlocked && eligible.length === 1) {
          setTargetId(eligible[0].id);
          setContext(null);
          return;
        }
      }
      if (data.platform === 'windows') {
        setWindowsHostReadyCache(isWindowsHostConfigurationReady(data));
      }
      setContext(data);
      setContextLoading(false);
    }).catch(caught => {
      if (applies()) {
        setContextLoading(false);
        setContextError(toApiError(caught));
      }
    });
    return () => controller.abort();
  }, [platform, targetId, targetNeeded, hasDeviceSelection, windowsSandbox, revision, locked, active]);

  const matchingContext = !contextLoading && context?.platform === platform && context.targetId === (targetId || null);
  const validTarget = !targetNeeded || Boolean(targetId && context?.choices.some(choice => choice.id === targetId && choice.selectable && choice.status === 'ready'));
  const blockedDeviceDiagnosis = context?.platform === 'android' && context.diagnostics?.checks.configuration.status === 'error' ? context.diagnostics : null;
  const deviceSelectionStatus = targetNeeded && targetId && !locked
    ? !matchingContext || blockedDeviceDiagnosis ? 'not checked' : !validTarget ? 'unavailable' : null
    : null;
  const customExeError = platform === 'windows' && windowsPreset === 'custom' && !customExePath.trim()
    ? 'Enter a relative or custom .exe executable path.'
    : null;
  const inputError = !goal.trim() ? 'Describe the application, actions, and expected result.'
    : goal.length > 16000 ? 'Use at most 16000 characters.'
      : /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/.test(goal) ? 'Remove control characters from the prompt.' : customExeError;
  const busy = bootstrap?.busy && !(snapshot?.terminal && bootstrap.activeTask?.requestId === snapshot.requestId);
  const blockedReason = locked ? (uncertain ? 'The start outcome is unknown. Recheck the server task before another start.' : 'A task is in progress.')
    : !bootstrap ? 'Checking server task state.' : bootstrapError ? bootstrapError.message
      : busy ? 'Another task is using this server.'
        : !platform || !platforms?.some(item => item.id === platform) ? 'Select a platform.' : !matchingContext ? 'Checking environment.'
          : blockedDeviceDiagnosis ? blockedDeviceDiagnosis.commands.prepare.message
            : !validTarget ? `Select a ${platform === 'web' ? 'browser' : 'device'}.`
              : !context?.diagnostics ? 'Environment diagnostics are unavailable. Recheck environment.'
                : !context.canStart || context.diagnostics.commands.prepare.status !== 'ready' ? 'Resolve the environment checks before starting.' : inputError;
  const canStart = blockedReason === null;

  const start = async () => {
    if (startLock.current || !canStart || !platform) return;
    startLock.current = true;
    ++contextGeneration.current;
    setStarting(true);
    setError(null);
    setLastSavedCasePath(null);
    submitted.current = null;
    setRequestId(null);
    try {
      const payload = needsTarget(platform)
        ? { platform, targetId, goal }
        : platform === 'windows'
          ? {
              platform: 'windows' as const,
              goal,
              ...(effectiveWindowsApp ? { app: effectiveWindowsApp } : {}),
              ...(effectiveSandbox ? { sandbox: effectiveSandbox } : {}),
            }
          : { platform: 'macos' as const, goal };
      const response = await controlPlaneClient.startQuickTest(payload);
      submitted.current = { requestId: response.requestId, goal: payload.goal };
      setRequestId(response.requestId);
    } catch (caught) {
      setError(toApiError(caught));
      if (!(caught instanceof ControlPlaneApiError) || caught.status < 400 || caught.status >= 500 || caught.body.code === 'invalid_error_response') setUncertain(true);
      await reconcile();
    } finally {
      startLock.current = false;
      setStarting(false);
    }
  };

  const startReplay = useCallback(async (payload: QuickTestReplayPayload) => {
    if (startLock.current) return false;
    startLock.current = true;
    ++contextGeneration.current;
    setStarting(true);
    setError(null);
    submitted.current = null;
    setRequestId(null);
    try {
      const response = await controlPlaneClient.replayQuickTestCase(payload);
      submitted.current = { requestId: response.requestId, goal: `Replay ${payload.casePath}` };
      setRequestId(response.requestId);
      return true;
    } catch (caught) {
      setError(toApiError(caught));
      if (!(caught instanceof ControlPlaneApiError) || caught.status < 400 || caught.status >= 500 || caught.body.code === 'invalid_error_response') setUncertain(true);
      await reconcile();
      return false;
    } finally {
      startLock.current = false;
      setStarting(false);
    }
  }, [reconcile]);

  const newTest = () => {
    if (starting || uncertain || (requestId && !snapshot?.terminal && streamError?.code !== 'run_ended')) return;
    ++contextGeneration.current;
    submitted.current = null;
    setRequestId(null);
    setError(null);
    setContext(null);
    setBootstrap(null);
    setRevision(value => value + 1);
    void reconcile(true);
  };

  const cancel = async () => {
    if (!requestId) return;
    try { await controlPlaneClient.cancelRun(requestId); }
    catch (caught) { setError(toApiError(caught)); }
  };

  const pendingGoal = starting && requestId === null ? goal
    : (!snapshot || snapshot.status === 'preparing') && submitted.current?.requestId === requestId ? submitted.current?.goal : undefined;

  const comparison: QuickTestComparison | null = snapshot?.terminal && snapshot.mode === 'strict'
    && typeof snapshot.result?.durationMs === 'number'
    && typeof snapshot.result?.baselineDurationMs === 'number'
    ? {
        exploreDurationMs: snapshot.result.baselineDurationMs,
        replayDurationMs: snapshot.result.durationMs,
        casePath: snapshot.source.casePath ?? null,
      }
    : null;

  return {
    bootstrap, platforms, platform, targetId, goal, context, choices, snapshot, connection, running, locked, starting, uncertain,
    pendingGoal,
    windowsPreset, setWindowsPreset,
    customExePath, setCustomExePath,
    windowsSandbox,
    setWindowsSandbox: (checked: boolean) => {
      if (locked || startLock.current || checked === windowsSandbox) return;
      contextController.current?.abort();
      ++contextGeneration.current;
      setWindowsSandbox(checked);
      setContext(null);
      setContextError(null);
      setContextLoading(Boolean(platform && active));
    },
    hostWindowsReady, effectiveWindowsApp, effectiveSandbox,
    lastSavedCasePath, setLastSavedCasePath,
    comparison,
    checkingContext: Boolean(platform && (contextLoading || !context) && !contextError && !locked && active),
    deviceSelectionStatus, targetNeeded, hasDeviceSelection,
    canStart, blockedReason, preparationFailed,
    error: identityError ?? error ?? snapshot?.error ?? bootstrapError ?? contextError ?? streamError,
    setGoal, setPlatform: (value: QuickTestPlatformId | '') => {
      if (locked || (targetNeeded && (startLock.current || value === platform))) return;
      if (needsTarget(value) && value !== platform) contextController.current?.abort();
      ++contextGeneration.current;
      selectionCleared.current = false;
      if (value !== 'windows') setWindowsHostReadyCache(false);
      setPlatform(value); setTargetId(''); setContext(null); setChoices([]);
    },
    setTargetId: (value: string) => {
      if (locked || (targetNeeded && startLock.current)) return;
      if (targetNeeded) selectionCleared.current = value === '';
      if (targetNeeded && value === targetId) return;
      ++contextGeneration.current;
      setTargetId(value); setContext(null);
    },
    start, startReplay, cancel, newTest, refresh: () => { ++contextGeneration.current; setContext(null); setRevision(value => value + 1); void reconcile(true); },
    ended: streamError?.code === 'run_ended',
  };
}
