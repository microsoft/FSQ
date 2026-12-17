import logoLight from '../../assets/logo-light.svg';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ControlPlaneShell } from './ControlPlaneShell';

it('exposes only the current destination in the narrow drawer and restores focus', async () => {
  vi.spyOn(window, 'matchMedia').mockReturnValue({ matches: true, addEventListener() {}, removeEventListener() {} } as unknown as MediaQueryList);
  try {
    const user = userEvent.setup();
    const onNavigate = vi.fn();
    render(<ControlPlaneShell activePage="runs" title="Runs" description="" onNavigate={onNavigate}><button>Outlet action</button></ControlPlaneShell>);
    expect(screen.queryByRole('button', { name: 'Runs' })).not.toBeInTheDocument();
    const open = screen.getByRole('button', { name: 'Open navigation' });
    await user.click(open);
    const close = screen.getByRole('button', { name: 'Close navigation' });
    expect(close).toHaveFocus();
    expect(screen.getByRole('button', { name: 'Runs' })).toHaveAttribute('aria-current', 'page');
    expect(screen.getByRole('navigation').querySelectorAll('[aria-current="page"]')).toHaveLength(1);
    await user.keyboard('{Shift>}{Tab}{/Shift}');
    expect(screen.getByRole('button', { name: 'Settings' })).toHaveFocus();
    await user.keyboard('{Tab}');
    expect(close).toHaveFocus();
    await user.keyboard('{Escape}');
    await waitFor(() => expect(open).toHaveFocus());
    expect(open).toHaveAttribute('aria-expanded', 'false');
    await user.click(open);
    await user.click(screen.getByRole('button', { name: 'Cases' }));
    expect(onNavigate).toHaveBeenCalledWith('cases');
    expect(open).toHaveFocus();
  } finally {
    vi.restoreAllMocks();
  }
});

it('bundles the supplied accessible FSQ logo', () => {
  render(<ControlPlaneShell activePage="settings" title="Settings" description="" onNavigate={vi.fn()}><div>Content</div></ControlPlaneShell>);
  expect(screen.getByRole('img', { name: 'FSQ' })).toHaveAttribute('src', logoLight);
});
