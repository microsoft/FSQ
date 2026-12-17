import { useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { Menu, X } from 'lucide-react';
import { ControlPlaneSidebar } from './ControlPlaneSidebar';
import type { ControlPlanePageId } from './navigation';
import './shell.css';

interface ControlPlaneShellProps {
  activePage: ControlPlanePageId;
  title: string;
  description: string;
  children: ReactNode;
  onNavigate: (page: ControlPlanePageId) => void;
  interactionLocked?: boolean;
}

export function ControlPlaneShell({ activePage, title, description, children, onNavigate, interactionLocked }: ControlPlaneShellProps) {
  const [drawerOpen, setDrawerOpen] = useState(false);
  const sidebarId = useId();
  const [narrow, setNarrow] = useState(() => window.matchMedia('(max-width: 980px)').matches);
  const toggleRef = useRef<HTMLButtonElement>(null);
  const drawerRef = useRef<HTMLElement>(null);

  useEffect(() => {
    const query = window.matchMedia('(max-width: 980px)');
    const update = () => {
      setNarrow(query.matches);
      if (!query.matches) setDrawerOpen(false);
    };
    update();
    query.addEventListener('change', update);
    return () => query.removeEventListener('change', update);
  }, []);

  useEffect(() => {
    if (!drawerOpen) return;
    const drawer = drawerRef.current;
    const getFocusable = () => drawer?.querySelectorAll<HTMLElement>('button:not([disabled]), [tabindex]:not([tabindex="-1"])');
    getFocusable()?.[0]?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        toggleRef.current?.focus();
        setDrawerOpen(false);
        return;
      }
      const controls = getFocusable();
      if (event.key !== 'Tab' || !controls?.length) return;
      const first = controls[0];
      const last = controls[controls.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [drawerOpen]);

  const closeDrawer = () => {
    if (drawerOpen) toggleRef.current?.focus();
    setDrawerOpen(false);
  };

  return (
    <div className="cp-shell">
      <button ref={toggleRef} className="cp-menu-button" type="button" aria-label="Open navigation"
        aria-expanded={drawerOpen} aria-controls={sidebarId} onClick={() => setDrawerOpen(true)}
      ><Menu aria-hidden="true" /></button>
      {drawerOpen && <button className="cp-drawer-scrim" type="button" tabIndex={-1} aria-label="Dismiss navigation overlay" onClick={closeDrawer} />}
      <aside ref={drawerRef} id={sidebarId} className={drawerOpen ? 'cp-sidebar cp-sidebar--open' : 'cp-sidebar'}
        aria-label="Control Plane sidebar" aria-hidden={narrow && !drawerOpen} inert={narrow && !drawerOpen}>
        <button className="cp-drawer-close" type="button" aria-label="Close navigation" onClick={closeDrawer}><X aria-hidden="true" /></button>
        <ControlPlaneSidebar interactionLocked={interactionLocked} activePage={activePage}
          onNavigate={page => { onNavigate(page); closeDrawer(); }} />
      </aside>
      <div className="cp-main-column" inert={narrow && drawerOpen}>
        <header className="cp-titlebar">
          <div className="cp-title-context"><strong>{title}</strong><small>{description}</small></div>
        </header>
        <main className="cp-page-outlet">{children}</main>
      </div>
    </div>
  );
}
