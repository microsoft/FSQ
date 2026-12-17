import logoLight from '../../assets/logo-light.svg';
import { CONTROL_PLANE_NAVIGATION, type ControlPlanePageId } from './navigation';

interface ControlPlaneSidebarProps {
  activePage: ControlPlanePageId;
  onNavigate: (page: ControlPlanePageId) => void;
  interactionLocked?: boolean;
}

export function ControlPlaneSidebar({ activePage, onNavigate, interactionLocked }: ControlPlaneSidebarProps) {
  return (
    <nav className="cp-sidebar-inner" aria-label="Control Plane navigation">
      <div className="cp-brand"><img className="cp-brand-logo" src={logoLight} alt="FSQ" width="400" height="120" /></div>
      {CONTROL_PLANE_NAVIGATION.map(({ id, label, Icon }) => (
        <button key={id} type="button" className="cp-nav-item"
          aria-current={activePage === id ? 'page' : undefined}
          disabled={interactionLocked && activePage !== id} onClick={() => onNavigate(id)}>
          <Icon aria-hidden="true" /><span>{label}</span>
        </button>
      ))}
    </nav>
  );
}
