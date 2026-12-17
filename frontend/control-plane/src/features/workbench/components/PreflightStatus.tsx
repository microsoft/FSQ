import { Check, Ellipsis, Minus, TriangleAlert } from 'lucide-react';
import { useId } from 'react';
import type { DiagnosticDetail, QuickDiagnostics, QuickTestPlatformId } from '../../../api/types';
import { PrerequisiteList } from './PrerequisiteList';
import ReactMarkdown from 'react-markdown';
import prerequisiteGuide from '../../../../../../docs/platform-prerequisites.md?raw';
import androidGuide from '../../../../../../docs/android-prerequisites.md?raw';

interface PreflightStatusProps {
  platform: QuickTestPlatformId | '';
  diagnostics: QuickDiagnostics | null;
  loading: boolean;
  onRecheck?: () => void;
  locked?: boolean;
}

const labels: Record<QuickTestPlatformId, string> = { android: 'Android', ios: 'iOS', macos: 'macOS', web: 'Web', windows: 'Windows' };
const guides = prerequisiteGuide.replaceAll('\r\n', '\n').split('\n## ');

function PreflightItem({ label, record }: { label: string; record: DiagnosticDetail }) {
  const { status, message, action } = record;
  return <li className={`preflight-item preflight-item--${status}`}>
    <span className="preflight-icon" aria-hidden="true">{status === 'ready' ? <Check /> : status === 'pending' ? <Ellipsis /> : status === 'not_applicable' ? <Minus /> : <TriangleAlert />}</span>
    <span><strong>{label}</strong><small>{message}</small>{action && status !== 'ready' && <small className="preflight-action">{action}</small>}</span>
  </li>;
}

export function PreflightStatus({ platform, diagnostics, loading, onRecheck, locked }: PreflightStatusProps) {
  const titleId = useId();
  const label = platform ? labels[platform] : '';
  const verdict = diagnostics?.commands.caseCreate;
  const prepare = diagnostics?.commands.prepare;
  const ready = verdict?.status === 'ready' && prepare?.status === 'ready';
  // The shared Doctor's prepare verdict governs identification, not executable Case readiness.
  const pending = (prepare?.status === 'ready' && verdict?.status === 'pending') || prepare?.status === 'pending';
  const message = pending ? verdict?.message : prepare?.message;
  const guide = platform === 'android' ? androidGuide : guides.find(section => section.startsWith(label + '\n'))?.slice(label.length + 1);
  return <section className="preflight preflight--environment" aria-labelledby={titleId} aria-busy={loading}>
    <div className="preflight-heading"><h3 id={titleId}>{label ? `${label} environment` : 'Preflight'}</h3><button type="button" className="button" disabled={loading || locked || !onRecheck} onClick={onRecheck}>{loading ? 'Checking…' : 'Recheck environment'}</button></div>
    <div className={`preflight-summary${ready && !loading ? ' preflight-summary--ready' : pending ? ' preflight-summary--pending' : ''}`} role="status">
      <strong>{loading ? `Checking ${label} environment…` : !platform ? 'Select a platform' : !diagnostics ? 'Environment check unavailable' : pending ? 'Awaiting application identification' : ready ? `${label} is ready` : `${label} needs attention`}</strong>
      <p>{loading ? 'Start is unavailable until checks complete.' : !platform ? 'Select a platform to check its environment.' : !diagnostics ? 'Recheck the environment to obtain current results.' : ready ? 'Preflight checks passed. Readiness is checked again before starting.' : message || 'Review the failed checks below.'}</p>
      {prepare?.status !== 'ready' && prepare?.action && <p>{prepare.action}</p>}
    </div>
    {!loading && diagnostics && <>
      <PrerequisiteList key={diagnostics.checkedAt} items={diagnostics.prerequisites} />
      <ul>
        <PreflightItem label="Platform" record={diagnostics.platform} />
        <PreflightItem label="Target" record={diagnostics.target} />
        <PreflightItem label="Provider" record={diagnostics.provider} />
      </ul>
      <p className="field-help">Checked at {new Date(diagnostics.checkedAt).toLocaleTimeString()}</p>
    </>}
    {guide && <details className="prerequisite-guide"><summary>{label} installation and troubleshooting</summary><ReactMarkdown>{guide}</ReactMarkdown></details>}
    {platform && <p className="field-help">{platform === 'android' ? 'Checks do not start ADB, initialize device automation or grant permissions. Ready does not guarantee Case success.' : platform === 'macos' ? 'Checks do not grant macOS Accessibility or Automation permissions.' : 'Checks do not launch the application. Readiness does not guarantee Case success.'}</p>}
  </section>;
}
