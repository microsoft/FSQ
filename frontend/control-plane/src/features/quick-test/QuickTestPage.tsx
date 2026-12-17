import { useEffect, useRef, useState } from 'react';
import { ChevronDown, ChevronRight, Copy, Check, Play, Save } from 'lucide-react';
import type {
  EvidenceTab,
  QuickTestChoice,
  QuickTestPlatformId,
  QuickTestReplayPayload,
  QuickTestSaveCaseResponse,
} from '../../api/types';
import { LiveEvidencePanel } from '../workbench/components/LiveEvidencePanel';
import { RunTimeline } from '../workbench/components/RunTimeline';
import { PreflightStatus } from '../workbench/components/PreflightStatus';
import { SaveCaseModal } from './SaveCaseModal';
import { runHash } from '../runs/runRoute';
import { useQuickTest, WINDOWS_TARGET_PRESETS, type WindowsTargetPreset } from './useQuickTest';
import './quick-test.css';

interface QuickTestPageProps {
  active: boolean;
  pendingReplay?: QuickTestReplayPayload | null;
  onReplayConsumed?: () => void;
}

function iosChoiceLabel(choice: QuickTestChoice) {
  const kind = choice.kind === 'simulator' ? 'Simulator' : choice.kind === 'device' ? 'Physical device' : 'Kind unknown';
  return `${choice.label} (${choice.id}) — ${kind} · ${choice.state ?? 'state unknown'} · ${choice.selectable && choice.status === 'ready' ? 'selectable' : choice.status === 'error' ? 'check failed' : 'unavailable'}`;
}

function formatDurationSeconds(ms: number): string {
  return `${(ms / 1000).toFixed(1)}s`;
}

function shellQuote(value: string): string {
  if (!value) return '""';
  if (/^[A-Za-z0-9_./:@%+=,-]+$/.test(value)) return value;
  return `"${value.replace(/\\/g, '\\\\').replace(/"/g, '\\"')}"`;
}

function renderSavedBannerMessage(savedBanner: QuickTestSaveCaseResponse) {
  if (savedBanner.path) {
    const idx = savedBanner.message.indexOf(savedBanner.path);
    if (idx !== -1) {
      return (
        <>
          {savedBanner.message.slice(0, idx)}
          <code>{savedBanner.path}</code>
          {savedBanner.message.slice(idx + savedBanner.path.length)}
        </>
      );
    }
    return (
      <>
        {savedBanner.message} <code>{savedBanner.path}</code>
      </>
    );
  }
  return savedBanner.message;
}

export function QuickTestPage({
  active,
  pendingReplay = null,
  onReplayConsumed,
}: QuickTestPageProps) {
  const test = useQuickTest(active);
  const [tab, setTab] = useState<EvidenceTab>('screen');
  const [step, setStep] = useState<string | null>(null);
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [copiedCli, setCopiedCli] = useState(false);
  const [saveModalOpen, setSaveModalOpen] = useState(false);
  const [savedBanner, setSavedBanner] = useState<QuickTestSaveCaseResponse | null>(null);
  const prompt = useRef<HTMLTextAreaElement>(null);
  const saveButtonRef = useRef<HTMLButtonElement>(null);
  const lastConsumedReplayRef = useRef<QuickTestReplayPayload | null>(null);
  const snapshot = test.snapshot;
  const iosDevice = test.platform === 'ios' ? test.choices.find(choice => choice.id === test.targetId) : undefined;
  const showWorkbench = test.starting || test.running;
  const status = snapshot?.status ?? (showWorkbench ? 'preparing' : null);
  const statusLabel = status === 'preparing' ? 'Preparing' : status === 'running' ? 'Running' : status ?? 'Awaiting server snapshot';
  const connectionNotice = snapshot?.terminal ? null
    : test.connection === 'reconnecting' ? 'Live updates were interrupted. Reconnecting…'
      : test.connection === 'polling' ? 'Live updates are unavailable. Checking test status periodically.' : null;

  useEffect(() => {
    if (!active || !pendingReplay || pendingReplay === lastConsumedReplayRef.current) return;
    lastConsumedReplayRef.current = pendingReplay;
    setTab('screen');
    setStep(null);
    setSavedBanner(null);
    void test.startReplay(pendingReplay).finally(() => {
      onReplayConsumed?.();
    });
  }, [active, pendingReplay, test, onReplayConsumed]);

  const newTest = () => {
    test.newTest();
    setStep(null);
    setTab('screen');
    setSaveModalOpen(false);
    setSavedBanner(null);
    requestAnimationFrame(() => prompt.current?.focus());
  };

  const isTerminal = snapshot?.terminal === true;
  const isExploreMode = snapshot?.mode === 'explore';
  const recordedYaml = typeof snapshot?.result?.recordedYaml === 'string'
    ? snapshot.result.recordedYaml
    : typeof snapshot?.result?.caseYaml === 'string'
      ? snapshot.result.caseYaml
      : typeof snapshot?.source?.caseYaml === 'string'
        ? snapshot.source.caseYaml
        : null;
  const hasValidRecording = Boolean(
    snapshot?.result?.hasRecordedCase
    || (recordedYaml && snapshot?.recordingDraft !== true)
  );
  const canSaveCase = Boolean(
    isTerminal
    && isExploreMode
    && snapshot?.status === 'success'
    && snapshot?.runId
    && hasValidRecording
  );
  const saveDisabledReason = !isTerminal
    ? null
    : !isExploreMode
      ? 'Replay runs already use a saved Case.'
      : snapshot?.status !== 'success'
        ? `Save Case requires a passing run (current status: ${snapshot?.status ?? 'unknown'}).`
        : !hasValidRecording
          ? 'No valid recorded Case YAML was produced by this run.'
          : null;

  const replayCasePath = test.lastSavedCasePath ?? savedBanner?.path ?? snapshot?.source?.casePath ?? null;
  const canReplayCase = Boolean(isTerminal && replayCasePath && !test.starting);
  const replayDisabledReason = isTerminal && !replayCasePath
    ? 'Save this Case first to run an independent strict replay.'
    : null;

  const targetSpec: Record<string, unknown> = {};
  if (test.platform === 'windows' && test.effectiveWindowsApp) {
    if (test.windowsPreset === 'custom') {
      targetSpec.app_path = test.effectiveWindowsApp;
    } else {
      targetSpec.app_id = test.effectiveWindowsApp;
    }
  }
  if (test.targetNeeded && test.targetId) {
    targetSpec.device_id = test.targetId;
  }

  const specPreview: Record<string, unknown> = {
    platform: test.platform || 'windows',
    goal: test.goal.trim() || '<goal>',
    save_case: false,
    ...(Object.keys(targetSpec).length > 0 ? { target: targetSpec } : {}),
    ...(test.platform === 'windows' && test.windowsSandbox && test.hostWindowsReady
      ? { sandbox: { backend: 'wsb' } }
      : {}),
  };

  const cliParts = ['fsq', 'case', 'create', '--save=false', '--platform', test.platform || 'windows'];
  if (test.targetNeeded && test.targetId) {
    cliParts.push('--target-id', shellQuote(test.targetId));
  }
  if (test.effectiveWindowsApp) {
    cliParts.push('--app', shellQuote(test.effectiveWindowsApp));
  }
  if (test.platform === 'windows' && test.windowsSandbox && test.hostWindowsReady) {
    cliParts.push('--sandbox', 'wsb');
  }
  cliParts.push('--goal', shellQuote(test.goal.trim() || 'Describe your test goal'));
  const cliCommand = cliParts.join(' ');

  const copyCli = async () => {
    try {
      await navigator.clipboard.writeText(cliCommand);
      setCopiedCli(true);
      window.setTimeout(() => setCopiedCli(false), 1800);
    } catch {
      // Clipboard may be unavailable in restricted contexts.
    }
  };

  const triggerReplay = () => {
    if (!replayCasePath) return;
    setTab('screen');
    setStep(null);
    const exploreBaselineMs = isExploreMode && typeof snapshot?.result?.durationMs === 'number'
      ? snapshot.result.durationMs
      : typeof snapshot?.result?.baselineDurationMs === 'number'
        ? snapshot.result.baselineDurationMs
        : undefined;
    const baselineRunId = isExploreMode && snapshot?.runId
      ? snapshot.runId
      : snapshot?.source?.baselineRunId;
    void test.startReplay({
      casePath: replayCasePath,
      ...(snapshot?.source?.app ? { app: snapshot.source.app } : {}),
      ...(snapshot?.source?.sandbox ? { sandbox: snapshot.source.sandbox } : {}),
      ...(baselineRunId ? { baselineRunId } : {}),
      ...(exploreBaselineMs !== undefined ? { baselineDurationMs: exploreBaselineMs } : {}),
    });
  };

  return (
    <div className={`devices-page quick-test-page${showWorkbench ? ' quick-test-page--workbench' : ''}`}>
      <header className="devices-intro">
        <h1>Create / Run</h1>
        <p>Describe what to test, the actions to take, and the expected result.</p>
      </header>
      {test.error && (
        <div className="page-notice" role="alert" data-error-code={test.error.code}>
          <strong>{test.error.message}</strong>
          <span>{test.error.action}</span>
        </div>
      )}
      {test.preparationFailed && !snapshot?.error && (
        <p role="status">{snapshot?.status}: {snapshot?.summary}</p>
      )}
      {test.uncertain && (
        <p role="status">The start outcome is unknown. Recheck the server task before another start. No request will be retried automatically.</p>
      )}
      {showWorkbench && connectionNotice && (
        <p className="page-notice" role="status">{connectionNotice}</p>
      )}

      {!showWorkbench && (
        <div className="operation-composer quick-test-setup">
          <section className="operation-card" aria-label="Quick Test preparation">
            <div className="quick-test-fields">
              <label htmlFor="quick-platform">Platform</label>
              <select
                id="quick-platform"
                value={test.platform}
                disabled={test.locked}
                onChange={event => test.setPlatform(event.target.value as QuickTestPlatformId | '')}
              >
                <option value="">Select a platform</option>
                {test.platforms?.map(platform => (
                  <option key={platform.id} value={platform.id}>{platform.label}</option>
                ))}
              </select>

              {test.targetNeeded && (
                <>
                  <label htmlFor="quick-target">{test.platform === 'web' ? 'Browser' : 'Device'}</label>
                  <select
                    id="quick-target"
                    value={test.targetId}
                    disabled={test.locked}
                    aria-describedby={iosDevice ? 'quick-device-details' : undefined}
                    onChange={event => test.setTargetId(event.target.value)}
                  >
                    <option value="">Select a {test.platform === 'web' ? 'browser' : 'device'}</option>
                    {(test.locked || test.targetNeeded) && test.targetId && !test.choices.some(choice => choice.id === test.targetId) && (
                      <option value={test.targetId} disabled={Boolean(test.deviceSelectionStatus)}>
                        {test.targetId}{test.deviceSelectionStatus ? ` — ${test.deviceSelectionStatus}` : ''}
                      </option>
                    )}
                    {test.choices.map(choice => (
                      <option
                        key={choice.id}
                        value={choice.id}
                        disabled={!choice.selectable || choice.status !== 'ready' || (choice.id === test.targetId && Boolean(test.deviceSelectionStatus))}
                      >
                        {test.platform === 'ios' ? iosChoiceLabel(choice) : choice.label}
                        {choice.id === test.targetId && test.deviceSelectionStatus ? ` — ${test.deviceSelectionStatus}` : ''}
                      </option>
                    ))}
                  </select>
                  {iosDevice && <p id="quick-device-details">{iosChoiceLabel(iosDevice)}</p>}
                </>
              )}

              {test.platform === 'windows' && (
                <div className="quick-test-windows-options">
                  <div className="quick-test-field-group">
                    <label htmlFor="quick-test-windows-target">Target preset</label>
                    <select
                      id="quick-test-windows-target"
                      value={test.windowsPreset}
                      disabled={test.locked}
                      onChange={event => test.setWindowsPreset(event.target.value as WindowsTargetPreset)}
                    >
                      {WINDOWS_TARGET_PRESETS.map(preset => (
                        <option key={preset.id} value={preset.id}>{preset.label}</option>
                      ))}
                    </select>
                  </div>

                  {test.windowsPreset === 'custom' && (
                    <div className="quick-test-field-group">
                      <label htmlFor="quick-test-custom-exe">Custom executable path</label>
                      <input
                        id="quick-test-custom-exe"
                        type="text"
                        value={test.customExePath}
                        disabled={test.locked}
                        placeholder="e.g. ./build/MyApp.exe or C:\Tools\MyApp.exe"
                        onChange={event => test.setCustomExePath(event.target.value)}
                      />
                    </div>
                  )}

                  <label className="quick-test-checkbox" htmlFor="quick-test-windows-sandbox">
                    <input
                      id="quick-test-windows-sandbox"
                      type="checkbox"
                      checked={test.windowsSandbox}
                      disabled={test.locked || !test.hostWindowsReady}
                      onChange={event => test.setWindowsSandbox(event.target.checked)}
                    />
                    <span>
                      Run inside Windows Sandbox (wsb)
                      {!test.hostWindowsReady && ' — requires a ready Windows host'}
                    </span>
                  </label>
                </div>
              )}

              <label htmlFor="quick-goal">What do you want to test?</label>
              <p id="quick-goal-help">
                Name {test.platform === 'web' ? 'the site or search subject' : 'the app'}, describe what to do, and explain what should happen.
                {test.platform === 'web' && ' For Web, provide a URL or describe a clear search goal.'} You can include technical identifiers here.
              </p>
              <textarea
                ref={prompt}
                id="quick-goal"
                aria-describedby="quick-goal-help"
                rows={7}
                value={test.goal}
                disabled={test.locked}
                onChange={event => test.setGoal(event.target.value)}
              />

              {!test.running && (
                <>
                  <button
                    className="button button--primary"
                    disabled={!test.canStart}
                    onClick={() => void test.start()}
                  >
                    {test.starting ? 'Starting Quick Test…' : 'Start Quick Test'}
                  </button>
                  {test.blockedReason && <p role="status">{test.blockedReason}</p>}
                </>
              )}

              <div className="quick-test-advanced">
                <button
                  type="button"
                  className="quick-test-advanced-toggle"
                  aria-expanded={advancedOpen}
                  aria-controls="quick-test-advanced-panel"
                  onClick={() => setAdvancedOpen(open => !open)}
                >
                  {advancedOpen ? <ChevronDown size={14} aria-hidden="true" /> : <ChevronRight size={14} aria-hidden="true" />}
                  <span>Advanced: Spec &amp; CLI Preview</span>
                </button>
                {advancedOpen && (
                  <div id="quick-test-advanced-panel" className="quick-test-advanced-panel">
                    <div className="quick-test-preview-block">
                      <div className="quick-test-preview-header">
                        <span>CLI command</span>
                        <button className="button button--compact" type="button" onClick={() => void copyCli()}>
                          {copiedCli ? <Check size={14} aria-hidden="true" /> : <Copy size={14} aria-hidden="true" />}
                          <span>{copiedCli ? 'Copied' : 'Copy CLI'}</span>
                        </button>
                      </div>
                      <pre className="quick-test-code-block"><code>{cliCommand}</code></pre>
                    </div>
                    <div className="quick-test-preview-block">
                      <div className="quick-test-preview-header">
                        <span>Derived QuickTestSpec JSON</span>
                      </div>
                      <pre className="quick-test-code-block"><code>{JSON.stringify(specPreview, null, 2)}</code></pre>
                    </div>
                  </div>
                )}
              </div>
            </div>
          </section>

          <aside className="composer-environment" aria-label="Environment checks">
            <PreflightStatus
              platform={test.platform}
              diagnostics={test.context?.diagnostics ?? null}
              loading={test.checkingContext}
              locked={test.starting || (test.running && !test.ended)}
              onRecheck={test.refresh}
            />
          </aside>
        </div>
      )}

      {showWorkbench && (
        <div className="run-context-bar">
          <div aria-label="Run context">
            <span className={`status-badge status-badge--${status ?? 'preparing'}`}>{statusLabel}</span>
            {snapshot?.application && <strong>{snapshot.application}</strong>}
            {snapshot && (
              <>
                <span>{snapshot.platform}</span>
                <span role="status">{snapshot.summary}</span>
              </>
            )}
          </div>
          <div className="toolbar-actions">
            {isTerminal && isExploreMode && (
              <button
                ref={saveButtonRef}
                className="button button--primary button--compact"
                type="button"
                disabled={!canSaveCase}
                title={saveDisabledReason ?? undefined}
                onClick={() => setSaveModalOpen(true)}
              >
                <Save size={14} aria-hidden="true" />
                <span>Save Case</span>
              </button>
            )}
            {isTerminal && (
              <button
                className="button button--compact"
                type="button"
                disabled={!canReplayCase}
                title={replayDisabledReason ?? undefined}
                onClick={triggerReplay}
              >
                <Play size={14} aria-hidden="true" />
                <span>Replay Case</span>
              </button>
            )}
            {snapshot?.terminal && snapshot.runId && (
              <a className="button button--compact" href={runHash({ platform: snapshot.platform, run: snapshot.runId })}>Open report</a>
            )}
          </div>
        </div>
      )}

      {showWorkbench && isTerminal && saveDisabledReason && isExploreMode && (
        <div className="quick-test-inline-note" role="status">
          Save Case unavailable: {saveDisabledReason}
        </div>
      )}

      {savedBanner && (
        <div className="page-notice quick-test-saved-banner" role="status">
          <span>
            {renderSavedBannerMessage(savedBanner)}
            {savedBanner.projectConfigUpdated ? ' · Updated fsq.yaml defaults.' : ''}
          </span>
          <button className="button button--compact" type="button" onClick={triggerReplay}>
            <Play size={14} aria-hidden="true" />
            <span>Replay Case</span>
          </button>
        </div>
      )}

      {test.comparison && (
        <div className="quick-test-comparison-bar" role="status" aria-label="Explore to Strict Replay timing comparison">
          <span className="quick-test-comparison-item">
            <strong>Explore</strong> {formatDurationSeconds(test.comparison.exploreDurationMs)}
          </span>
          <span className="quick-test-comparison-arrow" aria-hidden="true">→</span>
          <span className="quick-test-comparison-item">
            <strong>Strict Replay</strong> {formatDurationSeconds(test.comparison.replayDurationMs)}
          </span>
          {test.comparison.exploreDurationMs > test.comparison.replayDurationMs && test.comparison.replayDurationMs > 0 && (
            <span className="quick-test-badge">
              {(test.comparison.exploreDurationMs / test.comparison.replayDurationMs).toFixed(1)}x faster
            </span>
          )}
          {test.comparison.casePath && (
            <code className="quick-test-comparison-path">{test.comparison.casePath}</code>
          )}
        </div>
      )}

      {showWorkbench && (
        <div className="devices-workbench">
          <section className="operation-card">
            <header className="card-header"><h2>Activity</h2></header>
            <div className="operation-body operation-body--run">
              <RunTimeline
                snapshot={snapshot}
                pendingGoal={test.pendingGoal}
                selectedStepId={step}
                onSelectStep={setStep}
                onCancel={() => void test.cancel()}
                onNewRun={newTest}
              />
            </div>
          </section>
          <LiveEvidencePanel
            tab={tab}
            snapshot={snapshot}
            selectedStepId={step}
            platform={snapshot?.platform ?? (test.platform || null)}
            targetLabel={snapshot?.application ?? 'Application identity unavailable'}
            caseYaml={recordedYaml}
            showCaseYamlTab={true}
            onTabChange={setTab}
            onClearStep={() => setStep(null)}
          />
        </div>
      )}

      {test.ended && <button className="button" onClick={newTest}>New test</button>}

      {snapshot?.runId && snapshot.requestId && (
        <SaveCaseModal
          open={saveModalOpen}
          runId={snapshot.runId}
          requestId={snapshot.requestId}
          platform={snapshot.platform}
          returnFocusTo={saveButtonRef.current}
          onClose={() => setSaveModalOpen(false)}
          onSaved={result => {
            setSavedBanner(result);
            test.setLastSavedCasePath(result.path);
          }}
        />
      )}
    </div>
  );
}
