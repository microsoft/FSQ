import { useCallback, useEffect, useMemo, useState } from 'react';
import { ExternalLink, FileCode2, Play, RefreshCw, RotateCcw, Square } from 'lucide-react';
import { controlPlaneClient, toApiError } from '../../api/controlPlaneClient';
import { runHash } from '../runs/runRoute';
import type {
  ApiErrorBody,
  QuickTestCasesResponse,
  QuickTestPlatformId,
  QuickTestProjectCase,
  QuickTestReplayBatchSnapshot,
  QuickTestReplayPayload,
} from '../../api/types';

interface QuickTestCasesPageProps {
  active: boolean;
  onReplayCase: (payload: QuickTestReplayPayload) => Promise<void> | void;
  onNewQuickTest: () => void;
}

const PLATFORM_FILTERS: readonly { id: '' | QuickTestPlatformId; label: string }[] = [
  { id: '', label: 'All platforms' },
  { id: 'windows', label: 'Windows' },
  { id: 'macos', label: 'macOS' },
  { id: 'android', label: 'Android' },
  { id: 'ios', label: 'iOS' },
  { id: 'web', label: 'Web' },
];

export function QuickTestCasesPage({ active, onReplayCase, onNewQuickTest }: QuickTestCasesPageProps) {
  const [platformFilter, setPlatformFilter] = useState<'' | QuickTestPlatformId>('');
  const [data, setData] = useState<QuickTestCasesResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<ApiErrorBody | null>(null);
  const [selectedPath, setSelectedPath] = useState<string | null>(null);
  const [checkedPaths, setCheckedPaths] = useState<string[]>([]);
  const [replayingPath, setReplayingPath] = useState<string | null>(null);
  const [sandboxOverride, setSandboxOverride] = useState(false);
  const [failFastOverride, setFailFastOverride] = useState(false);
  const [appOverride, setAppOverride] = useState('');
  const [batch, setBatch] = useState<QuickTestReplayBatchSnapshot | null>(null);
  const [batchStarting, setBatchStarting] = useState(false);
  const [batchError, setBatchError] = useState<ApiErrorBody | null>(null);

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    setError(null);
    try {
      const response = await controlPlaneClient.quickTestCases(platformFilter || undefined, signal);
      if (signal?.aborted) return;
      setData(response);
      const validPaths = new Set(response.cases.filter(item => item.selectable).map(item => item.path));
      setCheckedPaths(current => current.filter(path => validPaths.has(path)));
      setSelectedPath(current => {
        if (current && response.cases.some(item => item.path === current)) return current;
        return response.cases[0]?.path ?? null;
      });
    } catch (caught) {
      if (signal?.aborted) return;
      const apiError = toApiError(caught);
      if (apiError.code !== 'aborted') setError(apiError);
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, [platformFilter]);

  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    void load(controller.signal);
    void controlPlaneClient.bootstrap(controller.signal).then(boot => {
      if (controller.signal.aborted) return;
      const activeTask = boot.activeTask;
      if (activeTask && activeTask.workflow === 'quick-test' && activeTask.mode === 'strict' && activeTask.requestId) {
        void controlPlaneClient.getQuickTestReplayBatch(activeTask.requestId, controller.signal).then(snapshot => {
          if (!controller.signal.aborted) setBatch(snapshot);
        }).catch(() => {
          // Active task may be a single-case replay rather than a batch; ignore 404.
        });
      }
    }).catch(() => {});
    return () => controller.abort();
  }, [active, load]);
  useEffect(() => {
    if (!active || !batch || batch.terminal) return;
    let cancelled = false;
    const timer = window.setInterval(() => {
      void controlPlaneClient.getQuickTestReplayBatch(batch.batchId).then(snapshot => {
        if (!cancelled) setBatch(snapshot);
      }).catch(caught => {
        if (!cancelled) {
          const apiError = toApiError(caught);
          if (apiError.code !== 'aborted') setBatchError(apiError);
        }
      });
    }, 600);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [active, batch]);

  const selectedCase: QuickTestProjectCase | null = data?.cases.find(item => item.path === selectedPath) ?? null;
  const batchRunning = Boolean(batch && !batch.terminal);

  const filteredSelectableCases = useMemo(
    () => (data?.cases ?? []).filter(item => item.selectable),
    [data],
  );
  const filteredPlatforms = useMemo(
    () => Array.from(new Set(filteredSelectableCases.map(item => item.platform).filter(Boolean))),
    [filteredSelectableCases],
  );
  const checkedCases = useMemo(
    () => (data?.cases ?? []).filter(item => checkedPaths.includes(item.path) && item.selectable),
    [data, checkedPaths],
  );
  const checkedPlatforms = useMemo(
    () => Array.from(new Set(checkedCases.map(item => item.platform).filter(Boolean))),
    [checkedCases],
  );
  const batchCaseStatusByPath = useMemo(() => {
    const map = new Map<string, string>();
    for (const item of batch?.cases ?? []) {
      map.set(item.casePath, item.status);
    }
    return map;
  }, [batch]);

  const failedBatchCasePaths = useMemo(
    () => (batch?.cases ?? []).filter(item => item.status !== 'success' && item.status !== 'pending' && item.status !== 'running').map(item => item.casePath),
    [batch],
  );

  const toggleCheck = (path: string) => {
    setCheckedPaths(current => (current.includes(path) ? current.filter(item => item !== path) : [...current, path]));
  };

  const toggleModuleCheck = (paths: string[]) => {
    setCheckedPaths(current => {
      const allSelected = paths.length > 0 && paths.every(path => current.includes(path));
      if (allSelected) return current.filter(path => !paths.includes(path));
      const next = new Set(current);
      for (const path of paths) next.add(path);
      return Array.from(next);
    });
  };
  const triggerReplay = async (item: QuickTestProjectCase) => {
    if (!item.selectable || replayingPath || batchRunning) return;
    setReplayingPath(item.path);
    try {
      const payload: QuickTestReplayPayload = {
        casePath: item.path,
        ...(appOverride.trim() ? { app: appOverride.trim() } : {}),
        ...(item.platform === 'windows' && sandboxOverride ? { sandbox: 'wsb' } : {}),
      };
      await onReplayCase(payload);
    } finally {
      setReplayingPath(null);
    }
  };

  const startBatchReplay = async (casePaths: string[], platform?: QuickTestPlatformId | null) => {
    if (!casePaths.length || batchStarting || batchRunning) return;
    setBatchStarting(true);
    setBatchError(null);
    try {
      const effectivePlatform = platform ?? checkedPlatforms[0] ?? null;
      const snapshot = await controlPlaneClient.replayQuickTestBatch({
        casePaths,
        ...(appOverride.trim() ? { app: appOverride.trim() } : {}),
        ...(effectivePlatform === 'windows' && sandboxOverride ? { sandbox: 'wsb' } : {}),
        failFast: failFastOverride,
      });
      setBatch(snapshot);
    } catch (caught) {
      const apiError = toApiError(caught);
      if (apiError.code !== 'aborted') setBatchError(apiError);
    } finally {
      setBatchStarting(false);
    }
  };

  const cancelBatch = async () => {
    if (!batch || batch.terminal) return;
    try {
      const snapshot = await controlPlaneClient.cancelQuickTestReplayBatch(batch.batchId);
      setBatch(snapshot);
    } catch (caught) {
      const apiError = toApiError(caught);
      if (apiError.code !== 'aborted') setBatchError(apiError);
    }
  };

  return (
    <div className="quick-test-cases-page">
      <div className="toolbar">
        <div className="toolbar-controls">
          <div className="control-group">
            <label htmlFor="quick-test-cases-platform">Platform</label>
            <select
              id="quick-test-cases-platform"
              value={platformFilter}
              onChange={event => setPlatformFilter(event.target.value as '' | QuickTestPlatformId)}
            >
              {PLATFORM_FILTERS.map(item => (
                <option key={item.id || 'all'} value={item.id}>{item.label}</option>
              ))}
            </select>
          </div>
          <span className="status-pill">{data ? `${data.cases.length} case${data.cases.length === 1 ? '' : 's'}` : loading ? 'Scanning…' : 'Ready'}</span>
          {checkedCases.length > 0 && (
            <span className="status-pill">{checkedCases.length} selected</span>
          )}
        </div>
        <div className="toolbar-actions">
          <label className="quick-test-checkbox" htmlFor="quick-test-batch-fail-fast">
            <input
              id="quick-test-batch-fail-fast"
              type="checkbox"
              checked={failFastOverride}
              onChange={event => setFailFastOverride(event.target.checked)}
            />
            <span>Fail-fast</span>
          </label>
          <button
            className="button button--primary button--compact"
            type="button"
            disabled={checkedCases.length === 0 || checkedPlatforms.length !== 1 || batchStarting || batchRunning}
            title={checkedPlatforms.length > 1 ? 'Select Cases from one platform for batch replay' : undefined}
            onClick={() => void startBatchReplay(checkedCases.map(item => item.path), checkedPlatforms[0] as QuickTestPlatformId)}
          >
            <Play size={14} aria-hidden="true" />
            <span>{batchStarting ? 'Starting…' : `Replay Selected (${checkedCases.length})`}</span>
          </button>
          <button
            className="button button--compact"
            type="button"
            disabled={filteredSelectableCases.length === 0 || filteredPlatforms.length !== 1 || batchStarting || batchRunning}
            title={filteredPlatforms.length > 1 ? 'Filter to a single platform to replay all filtered Cases' : undefined}
            onClick={() => void startBatchReplay(filteredSelectableCases.map(item => item.path), filteredPlatforms[0] as QuickTestPlatformId)}
          >
            <Play size={14} aria-hidden="true" />
            <span>Replay Filtered</span>
          </button>
          <button className="button button--compact" type="button" onClick={() => void load()} disabled={loading}>
            <RefreshCw size={14} aria-hidden="true" />
            <span>Refresh</span>
          </button>
          <button className="button button--primary button--compact" type="button" onClick={onNewQuickTest}>
            New Quick Test
          </button>
        </div>
      </div>

      {checkedPlatforms.length > 1 && (
        <div className="error-box" role="alert">
          <strong>Selected Cases span multiple platforms ({checkedPlatforms.join(', ')}).</strong>
          <p>Select Cases from a single platform before starting a batch replay.</p>
        </div>
      )}

      {batchError && (
        <div className="error-box" role="alert">
          <strong>{batchError.message}</strong>
          {batchError.action && <p>{batchError.action}</p>}
        </div>
      )}

      {batch && (
        <section className="operation-card quick-test-batch-banner" aria-label="Batch replay progress">
          <header className="card-header">
            <div>
              <h2>Batch Replay ({batch.platform}) — {batch.status}</h2>
              <p>
                Batch {batch.currentIndex ?? batch.completed} / {batch.total} · Passed {batch.passed} · Failed {batch.failed + batch.error + batch.inconclusive}
                {batch.skipped > 0 ? ` · Skipped ${batch.skipped}` : ''}
              </p>
            </div>
            <div className="toolbar-actions">
              {!batch.terminal ? (
                <button className="button button--compact" type="button" onClick={() => void cancelBatch()} disabled={batch.cancelRequested}>
                  <Square size={14} aria-hidden="true" />
                  <span>{batch.cancelRequested ? 'Stopping…' : 'Stop Batch'}</span>
                </button>
              ) : failedBatchCasePaths.length > 0 ? (
                <button
                  className="button button--primary button--compact"
                  type="button"
                  disabled={batchStarting}
                  onClick={() => void startBatchReplay(failedBatchCasePaths, batch.platform)}
                >
                  <RotateCcw size={14} aria-hidden="true" />
                  <span>Retry Failed ({failedBatchCasePaths.length})</span>
                </button>
              ) : null}
            </div>
          </header>
          <div className="quick-test-fields">
            <progress value={batch.completed} max={Math.max(batch.total, 1)} aria-label="Batch replay completion" />
            <div className="toolbar-controls">
              <span className="status-pill">{batch.completed}/{batch.total} done</span>
              <span className="status-pill">{batch.passed} passed</span>
              <span className="status-pill">{batch.failed + batch.error + batch.inconclusive} failed</span>
              {batch.skipped > 0 && <span className="status-pill">{batch.skipped} skipped</span>}
              {batch.currentCasePath && <span className="quick-test-muted">Running: <code>{batch.currentCasePath}</code></span>}
            </div>
            {batch.terminal && batch.status === 'error' && (
              <div className="error-box" role="alert">
                <strong>{batch.errorDetail?.message || batch.summary}</strong>
                {batch.errorDetail?.action && <p>{batch.errorDetail.action}</p>}
              </div>
            )}
            {batch.terminal && (
              <table className="quick-test-batch-table" aria-label="Batch replay summary">
                <thead>
                  <tr>
                    <th>Case</th>
                    <th>Status</th>
                    <th>Duration</th>
                    <th>Diagnosis</th>
                    <th>Report</th>
                  </tr>
                </thead>
                <tbody>
                  {batch.cases.map(item => (
                    <tr key={item.casePath}>
                      <td>
                        <strong>{item.caseName || item.caseId}</strong>
                        <div className="quick-test-muted"><code>{item.casePath}</code></div>
                      </td>
                      <td><span className="status-pill">{item.status === 'pending' ? 'Not run' : item.status}</span></td>
                      <td>{typeof item.durationMs === 'number' ? `${(item.durationMs / 1000).toFixed(2)}s` : '—'}</td>
                      <td>{item.diagnosisSummary || item.errorMessage || '—'}</td>
                      <td>
                        {item.runId ? (
                          <a
                            className="button button--compact"
                            href={runHash({ platform: item.platform, run: item.runId })}
                          >
                            <ExternalLink size={12} aria-hidden="true" />
                            <span>Open report</span>
                          </a>
                        ) : '—'}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </section>
      )}
      {error && (
        <div className="error-box" role="alert">
          <strong>{error.message}</strong>
          {error.action && <p>{error.action}</p>}
        </div>
      )}

      {data?.truncated && (
        <div className="status-banner" role="status">
          Showing the first {data.cases.length} Case files under <code>{data.root}</code>.
        </div>
      )}

      {!loading && data && data.cases.length === 0 ? (
        <section className="operation-card quick-test-cases-empty">
          <header className="card-header">
            <h2>No saved Cases yet</h2>
          </header>
          <div className="quick-test-fields">
            <p>Run a passing Quick Test and choose <strong>Save Case</strong> to store reusable <code>.fsq.yaml</code> files under <code>fsq-tests/</code>.</p>
            <div>
              <button className="button button--primary" type="button" onClick={onNewQuickTest}>
                Start a Quick Test
              </button>
            </div>
          </div>
        </section>
      ) : (
        <div className="quick-test-cases-grid">
          <section className="operation-card quick-test-cases-list-card" aria-label="Saved project Cases">
            <header className="card-header">
              <div>
                <h2>Project Cases</h2>
                <p>Read-only scan of <code>fsq-tests/**/*.fsq.yaml</code></p>
              </div>
            </header>
            <div className="quick-test-cases-groups">
              {loading && !data ? (
                <p className="quick-test-muted">Scanning <code>fsq-tests/</code>…</p>
              ) : (
                (data?.groups ?? []).map(group => {
                  const runnableGroupCases = group.cases.filter(item => item.selectable);
                  const runnableGroupPaths = runnableGroupCases.map(item => item.path);
                  const allModuleSelected = runnableGroupPaths.length > 0 && runnableGroupPaths.every(path => checkedPaths.includes(path));
                  return (
                    <div key={`${group.platform}/${group.module}`} className="quick-test-case-group">
                      <div className="quick-test-case-group-header">
                        {runnableGroupPaths.length > 0 && (
                          <input
                            type="checkbox"
                            aria-label={`Select all cases in ${group.platform}/${group.module}`}
                            checked={allModuleSelected}
                            disabled={batchRunning}
                            onChange={() => toggleModuleCheck(runnableGroupPaths)}
                          />
                        )}
                        <span className="quick-test-badge">{group.platform}</span>
                        <strong>{group.module}</strong>
                        <span className="quick-test-muted">{group.cases.length}</span>
                        {runnableGroupCases.length > 0 && (
                          <button
                            type="button"
                            className="button button--compact"
                            disabled={batchStarting || batchRunning}
                            onClick={() => void startBatchReplay(runnableGroupPaths, group.platform as QuickTestPlatformId)}
                          >
                            <Play size={12} aria-hidden="true" />
                            <span>Run Module</span>
                          </button>
                        )}
                      </div>
                      <ul className="quick-test-case-items">
                        {group.cases.map(item => {
                          const selected = item.path === selectedPath;
                          const checked = checkedPaths.includes(item.path);
                          const batchStatus = batchCaseStatusByPath.get(item.path);
                          return (
                            <li key={item.path} className="quick-test-case-row">
                              <input
                                type="checkbox"
                                aria-label={`Select ${item.name} for batch replay`}
                                checked={checked}
                                disabled={!item.selectable || batchRunning}
                                onChange={() => toggleCheck(item.path)}
                              />
                              <button
                                type="button"
                                className={`quick-test-case-item${selected ? ' quick-test-case-item--selected' : ''}`}
                                aria-current={selected ? 'true' : undefined}
                                onClick={() => { setSelectedPath(item.path); setAppOverride(''); setSandboxOverride(false); }}
                              >
                                <span className="quick-test-case-item-title">
                                  <FileCode2 size={14} aria-hidden="true" />
                                  <span>{item.name}</span>
                                  {batchStatus && <span className="status-pill">{batchStatus}</span>}
                                </span>
                                <span className="quick-test-case-item-meta">
                                  <span>{item.slug}.fsq.yaml</span>
                                  <span>{item.validationStatus === 'validated' ? `${item.commandCount} steps` : 'Invalid'}</span>
                                </span>
                              </button>
                            </li>
                          );
                        })}
                      </ul>
                    </div>
                  );
                })
              )}
            </div>
          </section>

          <section className="operation-card quick-test-case-detail-card" aria-label="Case detail and replay">
            {selectedCase ? (
              <>
                <header className="card-header quick-test-case-detail-header">
                  <div>
                    <h2>{selectedCase.name}</h2>
                    <p><code>{selectedCase.path}</code></p>
                  </div>
                  <button
                    className="button button--primary button--compact"
                    type="button"
                    disabled={!selectedCase.selectable || Boolean(replayingPath)}
                    onClick={() => void triggerReplay(selectedCase)}
                  >
                    <Play size={14} aria-hidden="true" />
                    <span>{replayingPath === selectedCase.path ? 'Starting…' : 'Replay Case'}</span>
                  </button>
                </header>
                <div className="quick-test-case-detail-body">
                  <dl className="quick-test-case-meta">
                    <div><dt>Platform</dt><dd>{selectedCase.platform ?? 'Unknown'}</dd></div>
                    <div><dt>Module</dt><dd>{selectedCase.module}</dd></div>
                    <div><dt>Steps</dt><dd>{selectedCase.commandCount}</dd></div>
                    <div><dt>Target appId</dt><dd><code>{selectedCase.appId ?? '—'}</code></dd></div>
                    <div><dt>Status</dt><dd>{selectedCase.validationStatus}</dd></div>
                  </dl>

                  {selectedCase.diagnostics.length > 0 && (
                    <div className="error-box" role="alert">
                      <strong>Validation issues</strong>
                      <ul>
                        {selectedCase.diagnostics.map((diag, idx) => <li key={idx}>{diag}</li>)}
                      </ul>
                    </div>
                  )}

                  {selectedCase.selectable && (
                    <div className="quick-test-replay-overrides">
                      <div className="quick-test-modal-field">
                        <label htmlFor="quick-test-replay-app-override">Optional app / executable override</label>
                        <input
                          id="quick-test-replay-app-override"
                          type="text"
                          value={appOverride}
                          placeholder={selectedCase.appId ? `Default: ${selectedCase.appId}` : 'Preset ID, appId, or .exe path'}
                          onChange={event => setAppOverride(event.target.value)}
                        />
                      </div>
                      {selectedCase.platform === 'windows' && (
                        <label className="quick-test-checkbox" htmlFor="quick-test-replay-wsb">
                          <input
                            id="quick-test-replay-wsb"
                            type="checkbox"
                            checked={sandboxOverride}
                            onChange={event => setSandboxOverride(event.target.checked)}
                          />
                          <span>Run strict replay inside Windows Sandbox (wsb)</span>
                        </label>
                      )}
                    </div>
                  )}

                  <div className="quick-test-case-yaml-section">
                    <h3>Case YAML</h3>
                    {selectedCase.yamlPreview ? (
                      <pre className="quick-test-yaml-preview" aria-label="Saved Case YAML"><code>{selectedCase.yamlPreview}</code></pre>
                    ) : (
                      <p className="quick-test-muted">YAML preview unavailable.</p>
                    )}
                  </div>
                </div>
              </>
            ) : (
              <div className="quick-test-fields">
                <p className="quick-test-muted">Select a Case to inspect its YAML and trigger strict replay.</p>
              </div>
            )}
          </section>
        </div>
      )}
    </div>
  );
}
