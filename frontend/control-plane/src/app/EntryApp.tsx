import { useEffect, useRef, useState } from 'react';
import type { ControlPlanePageId } from './shell/navigation';
import { ControlPlaneShell } from './shell/ControlPlaneShell';
import { ConfigPage } from '../features/config/ConfigPage';
import { QuickTestCasesPage } from '../features/quick-test/QuickTestCasesPage';
import { QuickTestPage } from '../features/quick-test/QuickTestPage';
import { parseRunRoute, runHash } from '../features/runs/runRoute';
import { RunsPage } from '../features/runs/RunsPage';
import type { QuickTestReplayPayload } from '../api/types';

const pages = {
  'quick-test': { hash: '#quick-test', title: 'Create / Run', description: 'Explore a goal, record a Case, or replay a saved Case.' },
  cases: { hash: '#quick-test/cases', title: 'Cases', description: 'Browse and replay Cases in the current project.' },
  runs: { hash: '#runs', title: 'Runs', description: 'Inspect persisted execution, verification, and evidence.' },
  settings: { hash: '#quick-test/settings', title: 'Settings', description: 'Manage the active model provider.' },
} satisfies Record<ControlPlanePageId, { hash: string; title: string; description: string }>;

export function EntryApp() {
  const [hash, setHash] = useState(window.location.hash);
  const runRoute = parseRunRoute(hash);
  const page = runRoute ? 'runs' : hash === pages.settings.hash ? 'settings' : hash === pages.cases.hash ? 'cases' : 'quick-test';
  const [visited, setVisited] = useState(() => new Set([page]));
  if (!visited.has(page)) setVisited(new Set(visited).add(page));
  const [dirty, setDirty] = useState(false);
  const [pending, setPending] = useState(false);
  const [uncertain, setUncertain] = useState(false);
  const [pendingReplay, setPendingReplay] = useState<QuickTestReplayPayload | null>(null);
  const accepted = useRef({ href: window.location.href, index: Number(window.history.state?.fsqIndex ?? 0) });
  const restoring = useRef(false);
  const canLeave = useRef<(hash: string) => boolean>(() => true);
  canLeave.current = (nextHash) => {
    if (page !== 'settings' || nextHash === pages.settings.hash) return true;
    if (pending) return false;
    if (uncertain && !window.confirm('The save result is unknown. Leaving does not cancel it. Continue?')) return false;
    return !dirty || window.confirm('Discard unsaved Provider changes?');
  };

  const navigate = (nextHash: string) => {
    if (nextHash === hash || restoring.current || !canLeave.current(nextHash)) return;
    const index = accepted.current.index + 1;
    window.history.pushState({ fsqIndex: index }, '', nextHash);
    accepted.current = { href: window.location.href, index };
    setHash(nextHash);
  };

  useEffect(() => {
    window.history.replaceState({ ...window.history.state, fsqIndex: accepted.current.index }, '');
    const onLocation = () => {
      const previous = accepted.current;
      const { href, hash: nextHash } = window.location;
      const index = window.history.state?.fsqIndex;
      if (href === previous.href && index === previous.index) {
        restoring.current = false;
        return;
      }
      if (restoring.current) return;
      if (!canLeave.current(nextHash)) {
        if (typeof index === 'number' && previous.index !== index) {
          // Traverse back to Settings without replacing the guarded destination's entry.
          restoring.current = true;
          window.history.go(previous.index - index);
        } else {
          window.history.replaceState({ fsqIndex: previous.index }, '', previous.href);
        }
        return;
      }
      const nextIndex = index ?? previous.index + 1;
      if (index === undefined) window.history.replaceState({ fsqIndex: nextIndex }, '');
      accepted.current = { href, index: nextIndex };
      setHash(nextHash);
    };
    window.addEventListener('hashchange', onLocation);
    window.addEventListener('popstate', onLocation);
    return () => {
      window.removeEventListener('hashchange', onLocation);
      window.removeEventListener('popstate', onLocation);
    };
  }, []);

  return <ControlPlaneShell
    activePage={page}
    title={pages[page].title}
    description={pages[page].description}
    onNavigate={destination => navigate(pages[destination].hash)}
    interactionLocked={pending}
  >
    {visited.has('quick-test') && <div className="quick-test-outlet" hidden={page !== 'quick-test'} inert={page !== 'quick-test'}>
      <QuickTestPage active={page === 'quick-test'} pendingReplay={pendingReplay} onReplayConsumed={() => setPendingReplay(null)} />
    </div>}
    {visited.has('cases') && <div hidden={page !== 'cases'} inert={page !== 'cases'}>
      <QuickTestCasesPage
        active={page === 'cases'}
        onReplayCase={payload => { setPendingReplay(payload); navigate(pages['quick-test'].hash); }}
        onNewQuickTest={() => navigate(pages['quick-test'].hash)}
      />
    </div>}
    {runRoute && <RunsPage key={runRoute.run ? runHash({ platform: runRoute.platform, run: runRoute.run }) : 'list'} route={runRoute} onNavigate={route => navigate(runHash(route))} />}
    {page === 'settings' && <ConfigPage onDirtyChange={setDirty} onSavePendingChange={setPending} onSaveUncertainChange={setUncertain} />}
  </ControlPlaneShell>;
}
