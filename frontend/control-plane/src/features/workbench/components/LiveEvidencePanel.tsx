import { ContentTabs } from '../../../shared/ContentTabs';
import { useId } from 'react';
import type { EvidenceTab, QuickTestPlatformId, RunSnapshot } from '../../../api/types';
import { RunLogsView } from './RunLogsView';
import { ReplayVideoView } from './ReplayVideoView';
import { ScreenView } from './ScreenView';
import { StepEvidenceView } from './StepEvidenceView';
import { UiSnapshotView } from './UiSnapshotView';

const baseTabs: { id: EvidenceTab; label: string }[] = [
  { id: 'screen', label: 'Screen' }, { id: 'ui-tree', label: 'UI Tree' }, { id: 'logs', label: 'Logs' },
];

interface LiveEvidencePanelProps {
  tab: EvidenceTab;
  snapshot: RunSnapshot | null;
  selectedStepId?: string | null;
  platform: QuickTestPlatformId | null;
  targetLabel: string;
  onTabChange: (tab: EvidenceTab) => void;
  onClearStep?: () => void;
  caseYaml?: string | null;
  showCaseYamlTab?: boolean;
}

export function LiveEvidencePanel({ tab, snapshot, selectedStepId = null, platform, targetLabel, onTabChange, onClearStep = () => undefined, caseYaml = null, showCaseYamlTab = false }: LiveEvidencePanelProps) {
  const id = useId();
  const resolvedCaseYaml = caseYaml
    ?? (typeof snapshot?.result?.recordedYaml === 'string' ? snapshot.result.recordedYaml : null)
    ?? (typeof snapshot?.result?.caseYaml === 'string' ? snapshot.result.caseYaml : null)
    ?? (typeof snapshot?.source?.caseYaml === 'string' ? snapshot.source.caseYaml : null);
  const tabs = (showCaseYamlTab || resolvedCaseYaml !== null)
    ? [...baseTabs, { id: 'case-yaml' as const, label: 'Case YAML' }]
    : baseTabs;
  const effectiveTab: EvidenceTab = tab === 'case-yaml' && !tabs.some(item => item.id === 'case-yaml') ? 'screen' : tab;
  return <section className="evidence-card" aria-labelledby={`${id}-live-evidence-title`}>
    <header className="card-header evidence-header"><div><h2 id={`${id}-live-evidence-title`}>Live evidence</h2><p>{platform ?? 'No platform'} · {selectedStepId ? `Action ${selectedStepId}` : targetLabel || 'No target selected'}</p></div>
      {selectedStepId && <button className="button evidence-replay-button" type="button" onClick={onClearStep}>Show run replay</button>}
      <ContentTabs label="Live evidence views" value={effectiveTab} onChange={onTabChange} className="evidence-tabs" items={tabs.map(item=>({id:item.id,label:item.label,tabId:`${id}-evidence-tab-${item.id}`,panelId:`${id}-evidence-panel-${item.id}`}))}/>
    </header>
    <div className="evidence-surface" id={`${id}-evidence-panel-${effectiveTab}`} role="tabpanel" aria-labelledby={`${id}-evidence-tab-${effectiveTab}`}>
      {effectiveTab === 'screen' && (snapshot?.terminal
        ? selectedStepId ? <StepEvidenceView requestId={snapshot.requestId} stepId={selectedStepId} kind="screen" platform={platform} targetLabel={targetLabel} /> : <ReplayVideoView requestId={snapshot.requestId} />
        : <ScreenView requestId={snapshot?.requestId ?? null} revision={snapshot?.screenshotRevision ?? 0} platform={platform} targetLabel={targetLabel} />)}
      {effectiveTab === 'ui-tree' && (snapshot?.terminal && selectedStepId
        ? <StepEvidenceView requestId={snapshot.requestId} stepId={selectedStepId} kind="ui-tree" platform={platform} targetLabel={targetLabel} />
        : <UiSnapshotView requestId={snapshot?.requestId ?? null} revision={snapshot?.uiSnapshotRevision ?? 0} />)}
      {effectiveTab === 'logs' && <RunLogsView events={snapshot?.events ?? []} active={Boolean(snapshot && !snapshot.terminal)} />}
      {effectiveTab === 'case-yaml' && (resolvedCaseYaml
        ? <pre className="quick-test-yaml-preview" aria-label="Case YAML preview"><code>{resolvedCaseYaml}</code></pre>
        : <div className="evidence-empty" role="status"><p>No valid recorded Case YAML is available yet.</p></div>)}
    </div>
    <footer className="evidence-footer"><span>{snapshot?.evidenceAvailable ? 'Evidence captured' : 'Awaiting evidence'}</span><span>{snapshot?.runId ? `Run ${snapshot.runId}` : 'No run allocated'}</span></footer>
  </section>;
}
