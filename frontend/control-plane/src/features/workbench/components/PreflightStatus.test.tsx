import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { PreflightStatus } from './PreflightStatus';
import { quickDiagnostics } from '../../../test/quickTestFixtures';

it('keeps target identification pending but does not hide a failed runtime prerequisite', () => {
  const diagnostics = quickDiagnostics();
  diagnostics.prerequisites.push({ identifier: 'appium_connect_runtime', code: 'runtime_unavailable', status: 'unavailable', message: 'Managed runtime missing', action: 'Install the runtime.', commands: [] });
  render(<PreflightStatus platform="macos" loading={false} diagnostics={diagnostics} />);
  const region = screen.getByRole('region', { name: 'macOS environment' });
  expect(within(region).getByRole('status')).toHaveTextContent('Awaiting application identification');
  expect(within(region).getByText('Managed runtime missing')).toBeVisible();
});

it('renders Android stopped-server guidance with copy only and packaged limits',async()=>{
  const bad={code:'android.adb_server_unavailable',status:'unavailable' as const,message:'Existing ADB server unavailable',action:'Start manually'};
  const diagnostics={...quickDiagnostics('android'),commands:{...quickDiagnostics('android').commands,caseCreate:bad,prepare:bad},prerequisites:[{identifier:'adb_server',code:'android.adb_server_unavailable',status:'unavailable' as const,message:bad.message,action:bad.action,commands:['adb start-server'] as string[]}]};
  render(<PreflightStatus platform="android" loading={false} diagnostics={diagnostics}/>);
  expect(screen.getByRole('heading',{name:'Android environment'})).toBeInTheDocument();
  expect(screen.getByRole('button',{name:'Copy command: adb start-server'})).toBeInTheDocument();
  expect(screen.queryByRole('button',{name:'Start server'})).not.toBeInTheDocument();
  await userEvent.click(screen.getByText('Android installation and troubleshooting',{selector:'summary'}));
  expect(screen.getByText(/Ordinary ADB commands/)).toBeVisible();
});

it('distinguishes a failed diagnostic request from a missing installation and permits retry',async()=>{
  const recheck=vi.fn();
  render(<PreflightStatus platform="macos" loading={false} diagnostics={null} onRecheck={recheck}/>);
  expect(screen.getByRole('status')).toHaveTextContent('Environment check unavailable');
  expect(screen.queryByText('Appium CLI')).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole('button',{name:'Recheck environment'}));
  expect(recheck).toHaveBeenCalledTimes(1);
});

it('renders the packaged setup guide on disclosure without a network request',async()=>{
  render(<PreflightStatus platform="macos" loading={false} diagnostics={quickDiagnostics()}/>);
  const summary=screen.getByText('macOS installation and troubleshooting');
  expect(summary.parentElement).not.toHaveAttribute('open');
  await userEvent.click(summary);
  expect(summary.parentElement).toHaveAttribute('open');
  expect(screen.getByText(/Install full Xcode from the Mac App Store/)).toBeVisible();
});
