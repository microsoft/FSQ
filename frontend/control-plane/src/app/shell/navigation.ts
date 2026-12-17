import { FileCode2, History, PanelTop, Settings } from 'lucide-react';

export type ControlPlanePageId = 'quick-test' | 'cases' | 'runs' | 'settings';

export const CONTROL_PLANE_NAVIGATION = [
  { id: 'quick-test', label: 'Create / Run', Icon: PanelTop },
  { id: 'cases', label: 'Cases', Icon: FileCode2 },
  { id: 'runs', label: 'Runs', Icon: History },
  { id: 'settings', label: 'Settings', Icon: Settings },
] as const satisfies readonly { id: ControlPlanePageId; label: string; Icon: typeof Settings }[];
